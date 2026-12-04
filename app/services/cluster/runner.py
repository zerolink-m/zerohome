"""Rights for ingest, motion and global background functions (CLUSTER_ENABLED only).

Two background loops:
  * heartbeat: register the node, then refresh `nodes.heartbeat_at` periodically;
  * reconcile: every LEASE_RENEW_INTERVAL_SECONDS (or sooner after request_reconcile()),
    for each function renew held leases, release what is no longer wanted, and acquire
    free ones. Local work runs only while we hold the lease.

Per-camera functions ('ingest', 'motion'): one lease per camera. Peers claim free
work and reserve handoffs in the database to reach a fair share.
Global functions ('healthcheck', 'switch_sync', 'connection_sync', 'tuya_events'): one lease
with resource_id 0; whoever takes it first runs the module's loop (start() every cycle is
idempotent), a node without the capability never takes it. No fair share for them.
Not under leases: 'session_cleanup' (idempotent, runs everywhere), 'motion_cleanup'
(deletes through the storage layer, idempotent, still runs on every node) and 'notify'
(its own loop takes that lease; see notify_worker).

Self-fencing: if a lease was not successfully renewed for TTL - RENEW seconds, local
work stops without waiting for another node to take the row. The clock starts at the
last successful renew (not at the start of the attempt) and is checked even while a
DB call is still in flight, so a slow query cannot eat the margin or hide a missed renew.

Media (CLUSTER_ENABLED only): this process also listens for fMP4 from other nodes
and, for a camera it does not own, pulls that fMP4 into the local hub while
somebody here is watching. CLUSTER_ENABLED=false starts neither side.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable

from sqlalchemy import select

from app.core.config import settings as app_settings
from app.db import session as db_session
from app.services.cluster import leases, rebalance
from app.services.cluster.identity import get_node_id, local_capabilities
from app.version import APP_VERSION

logger = logging.getLogger(__name__)

GLOBAL_RESOURCE_ID = 0
GLOBAL_FUNCTIONS = ("healthcheck", "switch_sync", "connection_sync", "tuya_events")
FUNCTIONS = ("ingest", "motion") + GLOBAL_FUNCTIONS
_STOP_CONFIRM_POLL_SECONDS = 1.0


@dataclass
class ClusterFunction:
    name: str
    select: Callable[[], Awaitable[dict[int, Any]]]  # cam_id -> payload that wanted cameras carry
    start: Callable[[int, Any], Awaitable[bool]]  # idempotent; True when work is running
    stop: Callable[[int], Awaitable[None]]
    prepare: Callable[[], Awaitable[None]] | None = None
    scope: str = "camera"  # "camera" (resource_id = cam id) or "global" (resource_id 0)
    # payload -> comparable; when it changes for a held camera, local work is restarted.
    fingerprint: Callable[[Any], Any] | None = None
    active: Callable[[int], bool] | None = None
    confirm_stop: Callable[[int], Awaitable[None]] | None = None


@dataclass
class _Held:
    lease: leases.Lease
    renewed_at: int
    task: asyncio.Task | None = None
    running: bool = False
    fp: Any = None
    draining: bool = False
    stopping: bool = False
    stop_task: asyncio.Task | None = None
    preparing_ingest: bool = False


def cam_fingerprint(cam: Any) -> str:
    """Digest of the camera fields that affect a running motion session. A digest, so the
    credentials never leave this process."""
    parts = [cam.enabled, cam.name, cam.proto, cam.addr, cam.port, cam.path, cam.username, cam.password]
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _global_function(name: str, start_fn: Callable[[], Any], stop_fn: Callable[[], Awaitable[None]]) -> ClusterFunction:
    async def select() -> dict[int, Any]:
        return {GLOBAL_RESOURCE_ID: None}

    async def start(_rid: int, _payload: Any) -> bool:
        start_fn()  # the modules' start() are sync, idempotent and only create the loop task
        return True

    async def stop(_rid: int) -> None:
        await stop_fn()

    return ClusterFunction(name, select, start, stop, scope="global")


def default_functions() -> list[ClusterFunction]:
    from app.models.cams import Cam
    from app.services import (connection_sync, healthcheck, motion_detection, motion_lifecycle,
                              switch_sync, tuya_events)
    from app.services.ingest import lifecycle as ingest_lifecycle

    async def ingest_start(cam_id: int, target: Any) -> bool:
        await ingest_lifecycle.get_supervisor().apply(cam_id, target)
        return True

    async def ingest_stop(cam_id: int) -> None:
        supervisor = ingest_lifecycle.peek_supervisor()
        if supervisor is not None:
            await supervisor.stop(cam_id)

    async def confirm_ingest_stop(cam_id: int) -> None:
        supervisor = ingest_lifecycle.peek_supervisor()
        if supervisor is not None:
            await supervisor.stop(cam_id, confirm=True)

    async def motion_select() -> dict[int, Any]:
        """cam_id -> fingerprint of the camera (a running session keeps its own copy of the
        camera row, so a changed camera needs a restart by the owner)."""
        ids = [cam_id for cam_id, _name in await motion_lifecycle.select_cams()]
        if not ids:
            return {}
        async with db_session.AsyncSessionLocal() as db:
            cams = (await db.execute(select(Cam).where(Cam.id.in_(ids)))).scalars().all()
        return {c.id: cam_fingerprint(c) for c in cams}

    async def motion_start(cam_id: int, _payload: Any) -> bool:
        return await motion_detection.start_motion_detection(cam_id)

    async def confirm_motion_stop(cam_id: int) -> None:
        await motion_detection.stop_motion_detection(cam_id, confirm=True)

    return [
        ClusterFunction("ingest", ingest_lifecycle.select_targets, ingest_start, ingest_stop,
                        prepare=ingest_lifecycle.prepare, confirm_stop=confirm_ingest_stop),
        ClusterFunction("motion", motion_select, motion_start, motion_detection.stop_motion_detection,
                        fingerprint=lambda payload: payload, active=motion_detection.is_motion_detection_active,
                        confirm_stop=confirm_motion_stop),
        _global_function("healthcheck", healthcheck.start, healthcheck.stop),
        _global_function("switch_sync", switch_sync.start, switch_sync.stop),
        _global_function("connection_sync", connection_sync.start, connection_sync.stop),
        _global_function("tuya_events", tuya_events.start, tuya_events.stop_all),
    ]


class ClusterRunner:
    def __init__(self, *, settings: Any = None, sessionmaker: Any = None,
                 clock: Callable[[], float] = time.time,
                 functions: list[ClusterFunction] | None = None, node_id: str | None = None,
                 holder: str | None = None) -> None:
        self.settings = settings or app_settings
        self._sessionmaker = sessionmaker
        self._clock = clock
        self._functions = functions
        self.node_id = node_id or get_node_id()
        # One token per process. A second process with the same NODE_ID has another.
        self.holder = holder or secrets.token_hex(16)
        self._held: dict[tuple[str, int], _Held] = {}
        self._orphan_since: dict[str, dict[int, int]] = {}
        self._tasks: list[asyncio.Task] = []
        self._started = False
        self._wake = asyncio.Event()
        self._media = None  # remote fMP4 pull; None unless cluster media is attached
        self._fence_enabled = True
        self._fence_poll_seconds = 1.0
        self._fence_lock = asyncio.Lock()

    def attach_media(self, media) -> None:
        """RemoteHub (or a test double): on_acquired / on_lost / has_local_viewers."""
        self._media = media

    # ----- helpers -----
    def _now(self) -> int:
        return int(self._clock())

    def _sm(self):
        return self._sessionmaker or db_session.AsyncSessionLocal

    def _funcs(self) -> list[ClusterFunction]:
        if self._functions is None:
            self._functions = default_functions()
        return self._functions

    @property
    def _ttl(self) -> int:
        return int(self.settings.LEASE_TTL_SECONDS)

    @property
    def _renew_interval(self) -> int:
        return int(self.settings.LEASE_RENEW_INTERVAL_SECONDS)

    async def _db(self, op: Callable[[Any], Awaitable[Any]]) -> Any:
        """One short DB operation in its own session, bounded by the renew interval.

        While it runs, the self-fence is checked on each poll. A slow query must not
        postpone the decision to stop work whose last successful renew is too old.
        """
        async def _run():
            async with self._sm()() as db:
                return await op(db)

        work = asyncio.create_task(_run())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(1.0, float(self._renew_interval))
        try:
            while not work.done():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                try:
                    await asyncio.wait_for(
                        asyncio.shield(work), timeout=min(self._fence_poll_seconds, remaining),
                    )
                except asyncio.TimeoutError:
                    if loop.time() >= deadline:
                        break
                    await self._fence()
            if not work.done():
                work.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await work
                raise asyncio.TimeoutError
            return work.result()
        except asyncio.CancelledError:
            work.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await work
            raise

    def held(self, function: str) -> set[int]:
        return {rid for (fn, rid) in self._held if fn == function}

    def request_reconcile(self) -> None:
        """Makes the next reconcile cycle run soon (camera changed on this node). Never raises;
        does nothing when the runner is not running."""
        if self._started:
            self._wake.set()

    # ----- lifecycle -----
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._fence_enabled = True
        caps = local_capabilities(self.settings)
        for f in self._funcs():
            if f.prepare is not None and caps.get(f.name):
                await f.prepare()
        await self._heartbeat(register=True)
        await self.reconcile_once()
        self._tasks = [
            asyncio.create_task(self._heartbeat_loop(), name="cluster-heartbeat"),
            asyncio.create_task(self._reconcile_loop(), name="cluster-reconcile"),
        ]

    async def stop(self) -> None:
        """Stop every local worker, then release its lease.

        Ingest and motion use the same ``stop`` as ``_drop``. Releasing first would
        leave a window where the right is free and ffmpeg is still alive. Global
        loops are stopped here too (nothing later in shutdown stops them); they were
        already stopped before release, and that order stays.
        """
        self._fence_enabled = False
        self._started = False
        tasks, self._tasks = self._tasks, []
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=5.0)
        unconfirmed: set[tuple[str, int]] = set()
        for f in self._funcs():
            for rid in sorted(self.held(f.name)):
                h = self._held[(f.name, rid)]
                if f.name in rebalance.CAMERA_FUNCTIONS:
                    if not await self._confirmed_stop(f, rid, h):
                        unconfirmed.add((f.name, rid))
                    continue
                self._cancel_start(h)
                if h.task is not None:
                    await asyncio.wait({h.task}, timeout=2.0)
                try:
                    await f.stop(rid)
                except Exception:
                    logger.exception("cluster: %s stop failed for cam %s", f.name, rid)
        for key, h in list(self._held.items()):
            if key in unconfirmed:
                continue
            try:
                await self._db(lambda db, lease=h.lease: leases.release(db, lease))
            except Exception:
                logger.warning("cluster: release %s/%s failed (lease will expire)", *key)
        self._held.clear()
        self._orphan_since.clear()

    # ----- heartbeat -----
    async def _heartbeat(self, register: bool = False) -> None:
        caps = local_capabilities(self.settings)
        fn = leases.register_node if register else leases.heartbeat
        try:
            await self._db(lambda db: fn(db, self.node_id, caps, self.settings.NODE_ADDRESS,
                                         APP_VERSION, self._now()))
        except Exception:
            if register:
                raise
            logger.warning("cluster: node heartbeat failed", exc_info=True)

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.settings.NODE_HEARTBEAT_INTERVAL_SECONDS)
            await self._heartbeat()

    async def _reconcile_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._renew_interval)
                await asyncio.sleep(0.5)  # coalesce a burst of camera changes
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            try:
                await self.reconcile_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("cluster: reconcile failed")

    # ----- local work -----
    def _cancel_start(self, h: _Held) -> None:
        if h.task is not None and not h.task.done() and not h.task.cancelling():
            h.task.cancel()

    async def _confirmed_stop(self, f: ClusterFunction, rid: int, h: _Held) -> bool:
        self._cancel_start(h)
        if h.task is not None:
            _, pending = await asyncio.wait({h.task}, timeout=2.0)
            if pending:
                return False
        if h.stop_task is None:
            stop = f.confirm_stop or f.stop
            h.stop_task = asyncio.create_task(stop(rid))
        # A slow stop continues in the background without delaying renewals
        # for unrelated cameras.
        _, pending = await asyncio.wait({h.stop_task}, timeout=_STOP_CONFIRM_POLL_SECONDS)
        if pending:
            return False
        task, h.stop_task = h.stop_task, None
        try:
            task.result()
        except (Exception, asyncio.CancelledError):
            logger.warning("cluster: %s cam %s stop was not confirmed", f.name, rid, exc_info=True)
            return False
        return True

    async def _drop(self, f: ClusterFunction, rid: int, *, release: bool) -> None:
        """Stop local work for the camera and forget the right (optionally release it).

        The lease stays in `_held` until local ingest has stopped, so a viewer cannot
        start a remote pull while ffmpeg is still feeding the same hub.
        """
        key = (f.name, rid)
        h = self._held.get(key)
        if h is None or h.stopping:
            return
        h.stopping = True
        h.draining |= f.name in rebalance.CAMERA_FUNCTIONS
        try:
            await self._stop_and_release(f, rid, h, release)
        finally:
            h.stopping = False

    async def _stop_and_release(self, f: ClusterFunction, rid: int, h: _Held, release: bool) -> None:
        had_viewers = False
        if self._media is not None and f.name == "ingest":
            try:
                had_viewers = bool(self._media.has_local_viewers(rid))
            except Exception:
                logger.exception("cluster: viewer check failed for cam %s", rid)
        if h.draining:
            if not await self._confirmed_stop(f, rid, h):
                return
        else:
            self._cancel_start(h)
            if h.task is not None:
                await asyncio.wait({h.task}, timeout=2.0)
            try:
                await f.stop(rid)
            except Exception:
                logger.exception("cluster: %s stop failed for cam %s", f.name, rid)
        self._held.pop((f.name, rid), None)
        if had_viewers and self._media is not None and f.name == "ingest":
            try:
                await self._media.on_lost(rid)
            except Exception:
                logger.exception("cluster: remote ingest start failed for cam %s", rid)
        if release:
            try:
                await self._db(lambda db: leases.release(
                    db, h.lease, now=self._now() if h.draining else None,
                ))
            except Exception:
                logger.warning("cluster: release %s/%s failed (lease will expire)", f.name, rid)

    async def _restart_local(self, f: ClusterFunction, rid: int, h: _Held) -> None:
        """Stops local work but keeps the right; the caller schedules a fresh start."""
        self._cancel_start(h)
        if h.task is not None:
            await asyncio.wait({h.task}, timeout=2.0)
        h.task, h.running = None, False
        try:
            await f.stop(rid)
        except Exception:
            logger.exception("cluster: %s stop failed for cam %s", f.name, rid)

    async def _fence(self) -> None:
        """Drop every right that was not renewed within TTL - RENEW (DB unreachable or stuck)."""
        if not self._fence_enabled or self._fence_lock.locked():
            return
        async with self._fence_lock:
            if not self._fence_enabled:
                return
            limit = self._ttl - self._renew_interval
            now = self._now()
            for f in self._funcs():
                for rid in sorted(self.held(f.name)):
                    held = self._held.get((f.name, rid))
                    if held is None:
                        continue
                    if now >= min(held.renewed_at + limit, held.lease.expires_at - self._renew_interval):
                        logger.error("cluster: %s cam %s not renewed for %ss, stopping local work",
                                     f.name, rid, now - held.renewed_at)
                        await self._drop(f, rid, release=False)

    def _schedule_start(self, f: ClusterFunction, rid: int, payload: Any) -> None:
        key = (f.name, rid)
        h = self._held[key]
        if h.task is not None and not h.task.done():
            return

        async def _go() -> None:
            try:
                if h.preparing_ingest:
                    try:
                        await self._media.on_acquired(rid)
                    except Exception:
                        logger.exception("cluster: remote ingest stop failed for cam %s", rid)
                    h.preparing_ingest = False
                if self._held.get(key) is not h or h.draining or self._now() >= h.lease.expires_at:
                    return
                h.running = bool(await f.start(rid, payload))
            except asyncio.CancelledError:
                raise
            except Exception:
                h.running = False
                logger.exception("cluster: %s start failed for cam %s", f.name, rid)

        h.task = asyncio.create_task(_go(), name=f"cluster-{f.name}-{rid}")

    async def _renew(self, db: Any, lease: leases.Lease, motion_active: bool | None) -> int | None:
        now = self._now()
        if await leases.renew(db, lease, self._ttl, now, motion_active=motion_active):
            return now + self._ttl
        return None

    async def drain(self) -> None:
        """Waits for in-flight start tasks (tests, shutdown)."""
        tasks = {h.task for h in self._held.values() if h.task is not None and not h.task.done()}
        if tasks:
            await asyncio.wait(tasks)

    # ----- reconcile -----
    async def reconcile_once(self) -> None:
        await self._fence()
        for f in self._funcs():
            try:
                await self._reconcile_function(f)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("cluster: reconcile of %s failed", f.name, exc_info=True)
                await self._fence()

    async def _reconcile_function(self, f: ClusterFunction) -> None:
        enabled = local_capabilities(self.settings).get(f.name)
        camera_function = f.name in rebalance.CAMERA_FUNCTIONS
        if not enabled and not camera_function:
            for rid in sorted(self.held(f.name)):
                await self._drop(f, rid, release=True)
            return

        try:
            desired = await asyncio.wait_for(f.select(), timeout=max(1, self._renew_interval)) if enabled else {}
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("cluster: %s camera selection failed", f.name, exc_info=True)
            desired = None  # keep what we have; only renew

        if desired is not None and not camera_function:
            for rid in sorted(self.held(f.name) - set(desired)):
                await self._drop(f, rid, release=True)  # deleted / disabled

        for rid in sorted(self.held(f.name)):
            h = self._held[(f.name, rid)]
            lease = h.lease
            try:
                # `now` is read inside the session, when the UPDATE actually runs.
                active = f.active(rid) if f.active is not None else None
                expires_at = await self._db(lambda db: self._renew(db, lease, active))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("cluster: renew %s/%s failed", f.name, rid, exc_info=True)
                continue
            current = self._held.get((f.name, rid))
            if current is None or current.lease is not lease:
                # Fenced while the renew was in flight. A late success must not keep
                # the row: local work is already stopped.
                if expires_at is not None:
                    try:
                        await self._db(lambda db, lease=lease: leases.release(db, lease))
                    except Exception:
                        logger.warning("cluster: release %s/%s after late renew failed", f.name, rid)
                continue
            if expires_at is not None:
                current.lease = replace(lease, expires_at=expires_at)
                current.renewed_at = self._now()
                # Keep the lease live while this process can renew but has not
                # confirmed that its local worker stopped.
                if current.draining or (desired is not None and rid not in desired):
                    await self._drop(f, rid, release=True)
            else:
                logger.warning("cluster: lost right %s/%s, stopping", f.name, rid)
                await self._drop(f, rid, release=False)

        if enabled and desired is not None:
            missing = [rid for rid in sorted(desired) if (f.name, rid) not in self._held]
            if camera_function:
                await self._reconcile_camera_assignments(f, desired, missing)
            else:
                for rid in missing:
                    lease = await self._db(lambda db: leases.try_acquire(
                        db, f.name, rid, self.node_id, self._ttl, self._now(), self.holder,
                    ))
                    if lease is not None:
                        self._on_acquired(f, lease)

        if desired is not None:
            for rid in sorted(self.held(f.name)):
                if rid not in desired:
                    continue
                h = self._held[(f.name, rid)]
                if h.draining:
                    continue
                if f.fingerprint is not None:
                    fp = f.fingerprint(desired[rid])
                    if h.fp is not None and h.fp != fp:
                        logger.info("cluster: %s cam %s changed, restarting local work", f.name, rid)
                        await self._restart_local(f, rid, h)
                    h.fp = fp
                self._schedule_start(f, rid, desired[rid])

    async def _reconcile_camera_assignments(self, f: ClusterFunction, desired: dict[int, Any],
                                            missing: list[int]) -> None:
        unowned_since = self._orphan_since.setdefault(f.name, {})
        for rid in unowned_since.keys() - desired.keys():
            del unowned_since[rid]
        changes = await self._db(lambda db: rebalance.reconcile(
            db, f.name, self.node_id, self.holder, desired.keys(), missing, unowned_since,
            self._now, self._ttl, self._renew_interval, int(self.settings.NODE_HEARTBEAT_INTERVAL_SECONDS),
        ))
        for lease in changes.acquired:
            self._on_acquired(f, lease)
        if changes.outgoing is not None:
            held = self._held.get((f.name, changes.outgoing))
            if held is not None and not held.draining:
                await self._drop(f, changes.outgoing, release=True)

    def _on_acquired(self, f: ClusterFunction, lease: leases.Lease) -> None:
        rid = lease.resource_id
        self._held[(f.name, rid)] = _Held(
            lease=lease,
            renewed_at=lease.expires_at - self._ttl,
            preparing_ingest=self._media is not None and f.name == "ingest",
        )
        logger.info("cluster: acquired %s cam %s (generation %s)", f.name, rid, lease.generation)


_runner: ClusterRunner | None = None


async def start() -> None:
    global _runner
    if not app_settings.CLUSTER_ENABLED or _runner is not None:
        return
    from app.services.cluster.remote_hub import RemoteHub, set_bridge

    runner = ClusterRunner()
    bridge = RemoteHub(runner=runner, settings=app_settings)
    _runner = runner
    set_bridge(bridge)
    runner.attach_media(bridge)
    try:
        await bridge.start()
        await runner.start()
    except (Exception, asyncio.CancelledError):
        await stop()
        raise


def request_reconcile() -> None:
    """Module-level shortcut for the camera hooks: no-op unless the runner is running."""
    runner = _runner
    if runner is not None:
        try:
            runner.request_reconcile()
        except Exception:
            logger.exception("cluster: request_reconcile failed")


def get_runner() -> ClusterRunner | None:
    return _runner


async def stop() -> None:
    global _runner
    from app.services.cluster.remote_hub import get_bridge, set_bridge

    # Drop remote pulls before leases are released, or losing `held` would start them.
    bridge = get_bridge()
    set_bridge(None)
    if bridge is not None:
        try:
            await bridge.stop()
        except Exception:
            logger.exception("cluster: remote hub failed to stop")
    runner, _runner = _runner, None
    if runner is None:
        return
    try:
        await runner.stop()
    except Exception:
        logger.exception("cluster: failed to stop cleanly")
