"""Reuse a logged-in Ucams client for each configured Ufanet connection."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

import aiohttp

if TYPE_CHECKING:
    from ufanet_async.services import UcamsClient

logger = logging.getLogger(__name__)
_IDLE_SECONDS = 1800
_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


@dataclass
class _Session:
    client: UcamsClient
    idle_since: float


_sessions: dict[int, _Session] = {}


async def _close_idle(now: float) -> None:
    expired = []
    for connection_id, session in list(_sessions.items()):
        lock = _locks.get(connection_id)
        if now - session.idle_since >= _IDLE_SECONDS and not (lock and lock.locked()):
            expired.append(_sessions.pop(connection_id).client)
    if expired:
        await asyncio.gather(*(client.close() for client in expired))


async def close_all() -> None:
    sessions = list(_sessions.values())
    _sessions.clear()
    await asyncio.gather(*(session.client.close() for session in sessions))


async def request(connection_id, contract, password, operation, *, description):
    from ufanet_async import UfanetConfig
    from ufanet_async.exceptions import AuthenticationError, HTTPError
    from ufanet_async.services import UcamsClient

    loop = asyncio.get_running_loop()
    await _close_idle(loop.time())
    lock = _locks.setdefault(connection_id, asyncio.Lock())
    async with lock:
        config = UfanetConfig(contract=contract, password=password)
        session = _sessions.get(connection_id)
        if session is not None and session.client.config != config:
            del _sessions[connection_id]
            await session.client.close()
            session = None

        for attempt in (1, 2):
            stage = 'login' if session is None else description
            try:
                if session is None:
                    client = UcamsClient(config)
                    try:
                        await client.start()
                        await client.login()
                    except BaseException:
                        await client.close()
                        raise
                    session = _sessions[connection_id] = _Session(client, loop.time())
                stage = description
                return await operation(session.client)
            except Exception as exc:
                status = exc.status if isinstance(exc, HTTPError) else None
                logger.warning("Ucams %s failed for connection %s (attempt %s, %s, status=%s)",
                               stage, connection_id, attempt, type(exc).__name__, status)
                expired = session is not None and (isinstance(exc, AuthenticationError) or status == 401)
                if expired:
                    del _sessions[connection_id]
                    await session.client.close()
                    session = None
                transient = isinstance(exc, (aiohttp.ServerDisconnectedError, aiohttp.ClientConnectionResetError))
                if attempt == 2 or not (expired or transient or status in (500, 502, 503, 504)):
                    raise
                if not expired:
                    await asyncio.sleep(0.25)
            finally:
                if session is not None:
                    session.idle_since = loop.time()
