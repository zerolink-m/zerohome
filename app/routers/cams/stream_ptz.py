import asyncio
from contextlib import aclosing
import time

from fastapi import Depends, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.codes import (
    BAD_GATEWAY,
    PTZ_NOT_CONFIGURED, SERVER_ERROR,
)
from app.core.errors import AppError
from app.core.introspection import supports
from app.core.rate_limit import PointBudget, rate_limit
from app.core.response import single
from app.core.security import TokenPayload
from app.db.session import get_db
from app.deps.auth import AccessContext, resolve_stream_access
from app.deps.request_body import SingleBody
from app.schemas.ptz import PTZCommandIn, PTZPositionOut
from app.services import device_activity, onvif_client, snapshot, stats_collector, stream_manager, ufanet_live, ufanet_media

from app.routers.cams._common import (
    _connection_viewer, _get_cam_for_access, _wait_until_view_access_ends, router, single_body_for_route,
)



STREAM_BUDGET = PointBudget("cams_stream", capacity=30, per_minute=30)
STREAM_OPEN_COST = 10
STREAM_ATTACH_COST = 3


async def _guest_chunks(queue, cam_id: int, viewer: TokenPayload):
    revocation = asyncio.create_task(_wait_until_view_access_ends(cam_id, viewer))
    next_chunk = None
    async with aclosing(stream_manager.iter_queue(queue)) as chunks:
        try:
            while not revocation.done():
                next_chunk = asyncio.create_task(anext(chunks))
                await asyncio.wait((revocation, next_chunk), return_when=asyncio.FIRST_COMPLETED)
                if revocation.done():
                    return
                try:
                    chunk = next_chunk.result()
                except StopAsyncIteration:
                    return
                next_chunk = None
                yield chunk
        finally:
            tasks = [task for task in (revocation, next_chunk) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class _LiveStreamResponse(StreamingResponse):
    def __init__(self, cam_id, session, queue, viewer: TokenPayload | None = None, *, actor: int | None = None):
        self._actor_id = actor
        self._watch_task: asyncio.Task | None = None
        chunks = stream_manager.iter_queue(queue) if viewer is None else _guest_chunks(queue, cam_id, viewer)
        headers = None if viewer is None else {"Cache-Control": "no-store"}
        super().__init__(chunks, media_type="video/mp4", headers=headers)
        self._cam_id, self._session, self._queue = cam_id, session, queue

    async def __call__(self, scope, receive, send):
        stats_collector.record_stream_active("legacy")
        try:
            await super().__call__(scope, receive, send)
        finally:
            stats_collector.record_stream_inactive("legacy")
            # Also detach when response startup fails before its iterator runs.
            try:
                await asyncio.shield(stream_manager.detach(self._cam_id, self._session, self._queue))
            finally:
                if self._watch_task is not None:
                    await asyncio.shield(self._watch_task)

    async def stream_response(self, send) -> None:
        async def send_with_timeout(message) -> None:
            async with asyncio.timeout(30):
                await send(message)
            # The init segment is not video. Subsequent chunks are complete moof+mdat fragments.
            if self._watch_task is None and message.get("body", b"")[4:8] == b"moof":
                self._watch_task = asyncio.create_task(device_activity.cam_watched(self._cam_id, self._actor_id))

        # Close the body iterator even if a socket write stalls.
        async with aclosing(self.body_iterator):
            await super().stream_response(send_with_timeout)


@router.get("/{id}/stream")
@supports("streaming")
async def stream_cam(
    id: int,
    request: Request,
    ctx: AccessContext = Depends(resolve_stream_access),
    db: AsyncSession = Depends(get_db),
):
    cam = await _get_cam_for_access(id, ctx, db, allow_connection=True)

    cloud = cam.connection_resource_id is not None
    cost = STREAM_ATTACH_COST if await stream_manager.has_active_session(cam.id) else STREAM_OPEN_COST
    await STREAM_BUDGET.charge(request, cost)

    try:
        if cloud:
            await ufanet_media.check_camera(db, cam)
            queue, session = await stream_manager.get_or_attach(cam, cloud_db=db)
        else:
            queue, session = await stream_manager.get_or_attach(cam)
    except (ufanet_live.LiveInputError, ValueError, OSError, stream_manager.StreamStartError) as exc:
        if cloud:
            raise AppError(BAD_GATEWAY, "Прямой поток Уфанет недоступен") from None
        if isinstance(exc, stream_manager.StreamStartError):
            raise AppError(SERVER_ERROR, str(exc)) from exc
        raise

    return _LiveStreamResponse(cam.id, session, queue, _connection_viewer(cam, ctx), actor=device_activity.actor_id(ctx))


@router.get("/{id}/ptz", dependencies=[Depends(rate_limit("cams_read", capacity=60, per_minute=60))])
async def get_ptz(
    id: int,
    ctx: AccessContext = Depends(resolve_stream_access),
    db: AsyncSession = Depends(get_db),
):
    cam = await _get_cam_for_access(id, ctx, db, allow_connection=True)
    if cam.control_proto is None:
        raise AppError(PTZ_NOT_CONFIGURED, "У камеры не задан control_proto — PTZ недоступен")

    position = await onvif_client.get_status(cam)
    return single("ptz", PTZPositionOut(**position).model_dump())


@router.post("/{id}/ptz", dependencies=[Depends(rate_limit("cams_ptz_move", capacity=15, per_minute=15))])
async def move_ptz(
    id: int,
    body: SingleBody[PTZCommandIn] = Depends(single_body_for_route("ptz", PTZCommandIn)),
    ctx: AccessContext = Depends(resolve_stream_access),
    db: AsyncSession = Depends(get_db),
):
    cam = await _get_cam_for_access(id, ctx, db, allow_connection=True)
    if cam.control_proto is None:
        raise AppError(PTZ_NOT_CONFIGURED, "У камеры не задан control_proto — PTZ недоступен")

    cmd = body.obj
    await onvif_client.absolute_move(cam, cmd.pan, cmd.tilt, cmd.zoom)
    await device_activity.cam_used(id, device_activity.actor_id(ctx))

    return single("ptz", {"id": id, "pan": cmd.pan, "tilt": cmd.tilt, "zoom": cmd.zoom})


@router.get("/{id}/snapshot", dependencies=[Depends(rate_limit("cams_snapshot_live", capacity=600, per_minute=600))])
@supports("x-snapshot")
async def get_live_snapshot(
    id: int,
    ctx: AccessContext = Depends(resolve_stream_access),
    db: AsyncSession = Depends(get_db),
):
    """Get live snapshot from camera (ONVIF or RTSP fallback)."""
    cam = await _get_cam_for_access(id, ctx, db, allow_connection=True)

    try:
        if cam.connection_resource_id is not None:
            jpeg_data = await ufanet_media.screenshot(db, cam)
            return Response(content=jpeg_data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
        jpeg_data = await snapshot.get_live_snapshot(cam)
        return Response(content=jpeg_data, media_type="image/jpeg")
    except snapshot.SnapshotError as exc:
        raise AppError(SERVER_ERROR, str(exc)) from exc
