"""A capability-scoped loopback HLS input for FFmpeg, not a public API."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
from collections import OrderedDict
from urllib.parse import urljoin, urlsplit

from aiohttp import web

from app.services import ufanet_media

_MAX_RELAYS = 32
_MAX_RESOURCES = 512
_MAX_IN_FLIGHT = 4
_active = set()
_SAFE_TAG = re.compile(
    r"#(?:EXT-X-(?:VERSION|TARGETDURATION|MEDIA-SEQUENCE|DISCONTINUITY-SEQUENCE):[0-9]{1,18}"
    r"|EXT-X-(?:DISCONTINUITY|INDEPENDENT-SEGMENTS|ENDLIST|GAP)"
    r"|EXT-X-PLAYLIST-TYPE:(?:EVENT|VOD))\Z"
)
_DURATION = re.compile(r"#EXTINF:([0-9]{1,8}(?:\.[0-9]{1,9})?)(?:,.*)?\Z")
_MAP = re.compile(r'#EXT-X-MAP:URI="([^"\r\n]+)"\Z')
_KEY = re.compile(r'#EXT-X-KEY:METHOD=AES-128,URI="([^"\r\n]+)"(,IV=0x[0-9a-fA-F]{32})?\Z')
_UNSUPPORTED = ("#EXT-X-STREAM-INF:", "#EXT-X-I-FRAME-STREAM-INF:", "#EXT-X-BYTERANGE:",
                "#EXT-X-SKIP:", "#EXT-X-I-FRAMES-ONLY", "#EXT-X-DEFINE:")


class LiveInputError(Exception):
    pass


def input_options(url: str, *, probe: bool = False) -> list[str]:
    # Only generated playlists go to this demuxer. No file/https/subprocess protocols.
    return ["-protocol_whitelist", "http,tcp,crypto", "-http_proxy", "", "-rw_timeout", "25000000",
            "-analyzeduration", "1000000", "-probesize", "1000000", "-fpsprobesize", "2",
            "-f", "hls", *([] if probe else ["-i"]), url]


def _rewrite(text: str, base: str, host: str) -> tuple[str, dict[str, tuple[str, bool]]]:
    lines = text.splitlines()
    if not lines or lines[0] != "#EXTM3U":
        raise ValueError("Invalid live media playlist")
    resources = {}

    def resource(uri: str, extension: str, key: bool = False) -> str:
        url = ufanet_media.checked_url(urljoin(base, uri), host)
        if urlsplit(url).path.lower().endswith('.m3u8'):
            raise ValueError("Nested playlists are not supported")
        name = hashlib.sha256(url.encode()).hexdigest() + extension
        resources[name] = (url, key)
        if len(resources) > _MAX_RESOURCES:
            raise ValueError("Too many live media resources")
        return name

    rewritten = ['#EXTM3U']
    pending = False
    segments = 0
    for raw in lines[1:]:
        line = raw.strip()
        if not line:
            continue
        if line.startswith(_UNSUPPORTED):
            raise ValueError("Unsupported live media playlist")
        if duration := _DURATION.fullmatch(line):
            if pending:
                raise ValueError("Missing live media segment")
            rewritten.append(f'#EXTINF:{duration[1]},')
            pending = True
        elif _SAFE_TAG.fullmatch(line) or line == '#EXT-X-KEY:METHOD=NONE':
            rewritten.append(line)
        elif line.startswith('#EXT-X-MAP:'):
            match = _MAP.fullmatch(line)
            if not match:
                raise ValueError("Unsupported live media init segment")
            rewritten.append(f'#EXT-X-MAP:URI="{resource(match[1], ".mp4")}"')
        elif line.startswith('#EXT-X-KEY:'):
            match = _KEY.fullmatch(line)
            if not match:
                raise ValueError("Unsupported live media encryption")
            rewritten.append(f'#EXT-X-KEY:METHOD=AES-128,URI="{resource(match[1], ".key", True)}"{match[2] or ""}')
        elif not line.startswith('#'):
            if not pending:
                raise ValueError("Invalid live media segment")
            suffix = urlsplit(line).path.rsplit('.', 1)[-1].lower()
            rewritten.append(resource(line, '.' + suffix if suffix in {'mp4', 'm4s', 'm4v', 'm4a', 'aac'} else '.ts'))
            pending = False
            segments += 1
        # Unknown tags and free-form titles/comments are never forwarded to FFmpeg.
    if pending or not segments:
        raise ValueError("Live media playlist contains no complete segment")
    return '\n'.join(rewritten) + '\n', resources


class Relay:
    """One loopback capability and a bounded resource table per consuming session."""

    def __init__(self, text: str, base: str, host: str):
        self._base = ufanet_media.checked_url(base, host)
        self._host = host
        self._prefix = '/' + secrets.token_urlsafe(24) + '/'
        self._playlist, resources = _rewrite(text, base, host)
        self._resources = OrderedDict(resources)
        self._refresh_after = asyncio.get_running_loop().time() + 1
        self._refresh_lock = asyncio.Lock()
        self._in_flight = 0
        self._runner: web.AppRunner | None = None
        self._closing: asyncio.Task | None = None
        self.url = ''

    @classmethod
    async def open(cls, db, cam) -> Relay:
        if len(_active) >= _MAX_RELAYS:
            raise LiveInputError('Слишком много активных потоков Уфанета')
        slot = object()
        _active.add(slot)
        relay = None
        try:
            relay = cls(*await ufanet_media.playlist(db, cam))
            relay._slot = slot
            app = web.Application()
            app.router.add_get(relay._prefix + '{name}', relay._handle, allow_head=False)
            relay._runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.5)
            await relay._runner.setup()
            site = web.TCPSite(relay._runner, '127.0.0.1', 0)
            await site.start()
            port = relay._runner.addresses[0][1]
            relay.url = f'http://127.0.0.1:{port}{relay._prefix}index.m3u8'
            return relay
        except BaseException:
            if relay is not None:
                await relay.close()
            else:
                _active.discard(slot)
            raise

    def stop(self) -> asyncio.Task:
        if self._closing is None:
            self._closing = asyncio.create_task(self._cleanup())
        return self._closing

    async def close(self) -> None:
        await asyncio.shield(self.stop())

    async def _cleanup(self) -> None:
        try:
            if self._runner is not None:
                await self._runner.cleanup()
        finally:
            _active.discard(self._slot)

    async def _refresh(self) -> str:
        async with self._refresh_lock:
            loop = asyncio.get_running_loop()
            if loop.time() >= self._refresh_after:
                data, _ = await ufanet_media.fetch(self._base, self._host, 1024 * 1024)
                playlist, resources = _rewrite(data.decode('utf-8-sig'), self._base, self._host)
                for name, entry in resources.items():
                    self._resources[name] = entry
                    self._resources.move_to_end(name)
                while len(self._resources) > _MAX_RESOURCES:
                    self._resources.popitem(last=False)
                self._playlist = playlist
                self._refresh_after = loop.time() + 1
            return self._playlist

    async def _handle(self, request: web.Request) -> web.Response:
        if self._in_flight >= _MAX_IN_FLIGHT:
            raise web.HTTPServiceUnavailable()
        self._in_flight += 1
        try:
            name = request.match_info['name']
            if name == 'index.m3u8':
                return web.Response(text=await self._refresh(), content_type='application/vnd.apple.mpegurl')
            entry = self._resources.get(name)
            if entry is None:
                raise web.HTTPNotFound()
            url, is_key = entry
            data, _ = await ufanet_media.fetch(url, self._host, 16 if is_key else 32 * 1024 * 1024)
            if is_key and len(data) != 16:
                raise ValueError("Invalid live media key")
            return web.Response(body=data, content_type='application/octet-stream')
        except web.HTTPException:
            raise
        except Exception:
            # Upstream failures may contain provider URLs and tokens. Never log or echo them.
            raise web.HTTPBadGateway() from None
        finally:
            self._in_flight -= 1
