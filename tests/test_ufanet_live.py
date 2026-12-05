"""Live cloud formats: real local FFmpeg, synthetic media, no provider network."""
import asyncio
import json
import shutil
import subprocess
from urllib.parse import urlsplit

import aiohttp
import pytest

from app.core.config import settings
from app.core.security import create_share_token
from app.models.connection import Connection, ConnectionCredentials, ConnectionResource
from app.models.sharing import Sharing
from app.services import stream_manager, ufanet_live, ufanet_media
from app.services.connection_sync.ufanet_cameras import materialize_ufanet_cameras
from app.services.webrtc_manager import session as rtc
from tests.conftest import bearer, mint_test_token
from tests.test_webrtc_ws import ws_connect

_HOST = 'cam.ufanet.ru'
_BASE = f'https://{_HOST}/media/index.m3u8?token=provider-secret'


@pytest.fixture
async def cloud(sessionmaker_, mk_user):
    owner = await mk_user('live-owner@example.org')
    stranger = await mk_user('live-stranger@example.org')
    async with sessionmaker_() as db:
        conn = Connection(uid=owner, provider='ufanet-smart-home', name='Home', meta={}, enabled=1, added_at=1, updated_at=1)
        db.add(conn)
        await db.flush()
        db.add(ConnectionCredentials(connection_id=conn.id, credentials={'contract': '001', 'password': 'secret'}, updated_at=1))
        db.add(ConnectionResource(connection_id=conn.id, resource_type='camera', external_id='001', name='Camera',
                                  capabilities={}, attributes={}, available=1, first_seen_at=1, last_seen_at=1))
        cam = (await materialize_ufanet_cameras(db, conn.id))[0]
        share = Sharing(uid=owner, device_type='cams', device_id=cam.id, type='stream', added_at=1, updated_at=1)
        db.add(share)
        await db.commit()
        return cam.id, await mint_test_token(owner), await mint_test_token(stranger), create_share_token(
            share.id, owner, 'stream', 'cams', cam.id, None, 600)


@pytest.fixture(params=['mpegts', 'fmp4'])
def fake_media(monkeypatch, tmp_path, request):
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        pytest.skip('Requires FFmpeg and FFprobe')
    monkeypatch.setattr(settings, 'FFMPEG_BINARY', ffmpeg)
    monkeypatch.setattr(settings, 'FFPROBE_BINARY', ffprobe)
    monkeypatch.setattr(settings, 'HLS_ENABLED', False)
    monkeypatch.setattr(settings, 'WEBRTC_ENABLED', True)
    monkeypatch.setattr(settings, 'INGEST_ENABLED', False)
    monkeypatch.setattr(settings, 'STREAM_IDLE_TIMEOUT_SECONDS', 0.05)
    monkeypatch.setattr(rtc, 'get_ice_servers', lambda: [])
    index = tmp_path / 'index.m3u8'
    subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=96x64:r=10',
                    '-t', '8', '-c:v', 'libx264', '-threads', '1', '-g', '10', '-sc_threshold', '0',
                    '-hls_time', '1', '-hls_list_size', '0', '-hls_segment_type', request.param,
                    '-hls_flags', 'omit_endlist', '-f', 'hls', str(index)], check=True, timeout=15)
    lines = index.read_text().replace('URI="init.mp4"', 'URI="init.mp4?token=provider-secret"').splitlines()
    lines = [line if line.startswith('#') else line + '?token=provider-secret' for line in lines]
    first = next(i for i, line in enumerate(lines) if line.startswith('#EXTINF'))
    # Publish the initial four segments, then advance the live window on reload.
    # A static live playlist can starve FFmpeg while it is still probing the input.
    calls = []
    published = first + 8

    def current():
        return '\n'.join(lines[:published]) + '\n'

    async def playlist(db, cam):
        await ufanet_media.check_camera(db, cam)
        return current(), _BASE, _HOST

    async def fetch(url, host, limit):
        nonlocal published
        parts = urlsplit(ufanet_media.checked_url(url, host))
        assert parts.query == 'token=provider-secret'
        assert parts.path.startswith('/media/')
        filename = parts.path.removeprefix('/media/')
        assert '/' not in filename and filename not in {'', '.', '..'}
        calls.append(filename)
        if filename == 'index.m3u8':
            published += 2
            return current().encode(), 'application/vnd.apple.mpegurl'
        return (tmp_path / filename).read_bytes(), 'application/octet-stream'

    monkeypatch.setattr(ufanet_media, 'playlist', playlist)
    monkeypatch.setattr(ufanet_media, 'fetch', fetch)
    return calls


async def test_cloud_fmp4_with_real_ffmpeg(app, client, cloud, fake_media):
    cid, owner, stranger, share = cloud
    path = f'/v1/cams/{cid}/stream'
    assert (await client.get(path, headers=bearer(stranger))).status_code in (403, 404)
    assert not fake_media
    disconnect = asyncio.Event()
    request_sent = False
    output = bytearray()
    status = []

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {'type': 'http.request', 'body': b'', 'more_body': False}
        await disconnect.wait()
        return {'type': 'http.disconnect'}

    async def send(msg):
        if msg['type'] == 'http.response.start':
            status.append(msg['status'])
            assert msg['status'] == 200
            assert dict(msg['headers'])[b'content-type'] == b'video/mp4'
        elif msg['type'] == 'http.response.body':
            output.extend(msg['body'])
            if b'moof' in output and b'mdat' in output:
                disconnect.set()

    scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1',
             'method': 'GET', 'scheme': 'http', 'path': path, 'raw_path': path.encode(), 'root_path': '',
             'query_string': f'token={share}'.encode(), 'headers': [(b'host', b'test'), (b'user-agent', b'pytest-UA/1.0')],
             'client': ('203.0.113.9', 5333), 'server': ('test', 80)}
    try:
        await asyncio.wait_for(app(scope, receive, send), 35)
        assert status == [200]
        assert output[4:8] == b'ftyp' and all(box in output for box in (b'moov', b'moof', b'mdat'))
        assert b'provider-secret' not in output and fake_media
        camera = (await client.get(f'/v1/cams/{cid}', headers=bearer(owner))).json()['data']['cam']
        assert camera['last_watched'] is not None and camera['last_watched_by'] is None
        async with asyncio.timeout(6):
            while ufanet_live._active:
                await asyncio.sleep(0.02)
        assert not await stream_manager.has_active_session(cid)
    finally:
        await stream_manager.stop(cid)


async def test_cloud_webrtc_offer_and_frame(app, client, cloud, fake_media, monkeypatch):
    cid, owner, stranger, _ = cloud
    assert (await ws_connect(app, cid, stranger))[:2] == (False, 1008)
    assert not fake_media
    # Capture the same track aiortc reads from; use real ffprobe/FFmpeg for a decoded frame.
    original = rtc.create_offer
    frames = []

    async def offer(session_id):
        sdp = await original(session_id)
        frame = await asyncio.wait_for(rtc._sessions[session_id].video_track.recv(), 12)
        frames.append((frame.width, frame.height))
        return sdp

    monkeypatch.setattr('app.routers.cams.webrtc.webrtc_manager.create_offer', offer)
    accepted, _, messages = await ws_connect(app, cid, owner, timeout=20)
    assert accepted and frames == [(96, 64)] and fake_media
    assert 'm=video' in json.loads(messages[0])['sdp']
    assert 'provider-secret' not in messages[0]
    camera = (await client.get(f'/v1/cams/{cid}', headers=bearer(owner))).json()['data']['cam']
    assert camera['last_watched'] is not None and camera['last_watched_by'] == camera['owner']
    assert not ufanet_live._active and not rtc._sessions


@pytest.mark.parametrize('entry', [
    'http://cam.ufanet.ru/segment.ts', 'https://other.ufanet.ru/segment.ts',
    'https://127.0.0.1/segment.ts', 'nested.m3u8',
    '#EXT-X-MAP:URI="file:///tmp/init.mp4"',
    '#EXT-X-KEY:METHOD=AES-128,URI="http://169.254.169.254/secret"',
    '#EXT-X-BYTERANGE:5@10',
])
def test_live_relay_rejects_unsafe_or_unsupported_resources(entry):
    with pytest.raises(ValueError):
        ufanet_live._rewrite(f'#EXTM3U\n#EXTINF:1,\n{entry}\n', _BASE, _HOST)


async def test_relay_only_exposes_generated_capabilities(monkeypatch):
    async def playlist(db, cam):
        return '#EXTM3U\n#EXT-X-COMMENT:URI="http://localhost/hidden"\n#EXTINF:1,\n1.ts?token=provider-secret\n', _BASE, _HOST

    async def fetch(url, host, limit):
        assert url == f'https://{_HOST}/media/1.ts?token=provider-secret'
        return b'synthetic', 'video/mp2t'

    monkeypatch.setattr(ufanet_media, 'playlist', playlist)
    monkeypatch.setattr(ufanet_media, 'fetch', fetch)
    relay = await ufanet_live.Relay.open(None, None)
    try:
        async with aiohttp.ClientSession() as client:
            async with client.get(relay.url) as response:
                body = await response.text()
            assert 'provider-secret' not in body and 'hidden' not in body
            async with client.get(relay.url.replace('index.m3u8', 'missing.ts')) as response:
                assert response.status == 404
            segment = next(line for line in body.splitlines() if not line.startswith('#'))
            async with client.get(relay.url.replace('index.m3u8', segment)) as response:
                assert await response.read() == b'synthetic'
    finally:
        await relay.close()
    assert not ufanet_live._active
