import asyncio
import logging
import time
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.codes import (
    BAD_REQUEST,
    FILE_NOT_FOUND,
    FORBIDDEN_RESOURCE,
    LOCKED,
    OBJECT_NOT_FOUND,
    PTZ_NOT_CONFIGURED,
    RECORDING_NOT_ALLOWED,
    SERVER_ERROR,
)
from app.core.config import settings
from app.core.errors import AppError
from app.core.introspection import declare
from app.core.rate_limit import PointBudget, rate_limit
from app.core.security import TokenPayload
from app.db import session as db_session
from app.db.session import get_db
from app.deps.auth import AccessContext, require_access, require_access_qs, resolve_record_access, resolve_stream_access
from app.deps.request_body import read_envelope, single_body
from app.models.cams import Cam
from app.models.connection import Connection, ConnectionResource
from app.models.invitation import Invitation
from app.models.sharing import Sharing
from app.models.user import User
from app.schemas.cams import (
    CamCreate,
    CamOutFull,
    CamOutRestricted,
    CamPatch,
)
from app.schemas.ptz import PTZCommandIn, PTZPositionOut
from app.schemas.recording import RecordingOut
from app.services import onvif_client, push, recordings, snapshot, stream_manager, hls_manager, webrtc_manager
from app.services.connection_access import camera_connection_access

router = APIRouter(prefix="/v1/cams", tags=["cams"])
logger = logging.getLogger(__name__)
_VIEWER_RECHECK_SECONDS = 5
_VIEWER_QUERY_TIMEOUT_SECONDS = 5


def single_body_for_route(key, schema):
    """Build a single-object body dependency without advertising bulk-only partial mode."""
    dependency = single_body(key, schema)
    dependency.cursed_functions = frozenset()
    dependency.cursed_meta = {}
    return dependency


async def optional_bulk_options(request: Request) -> bool:
    """Read optional DELETE Request object; body options override query options."""
    _, options = await read_envelope(request, optional=True)
    return options.partial_allowed


declare(optional_bulk_options, "partial")

# name -> column; public (API) field names, used for sort_by / search_column
CAM_LIST_COLUMNS = {
    "id": Cam.id,
    "name": Cam.name,
    "address": Cam.addr,
    "protocol": Cam.proto,
    "enabled": Cam.enabled,
    "added_at": Cam.added_at,
    "updated_at": Cam.updated_at,
}
BULK_MAX = 100

CONTROL_FIELDS = (
    "control_protocol",
    "control_address",
    "control_port",
    "control_username",
    "control_password",
)


def _invitation_exists_clause(payload: TokenPayload):
    return exists(
        select(Invitation.id)
        .join(User, func.lower(User.email) == func.lower(Invitation.email))
        .where(
            Invitation.device_type == "cams",
            Invitation.device_id == Cam.id,
            Invitation.status == "accepted",
            User.id == payload.uid,
        )
    )


def _visibility_where(payload: TokenPayload, *, allow_connection: bool = False):
    available = or_(Cam.connection_resource_id.is_(None), exists(
        select(ConnectionResource.id).join(Connection, Connection.id == ConnectionResource.connection_id).where(
            ConnectionResource.id == Cam.connection_resource_id,
            ConnectionResource.available == 1, Connection.enabled == 1,
        )
    ))
    if payload.role == "admin":
        return available
    invitation = _invitation_exists_clause(payload)
    if allow_connection:
        invitation = or_(invitation, camera_connection_access(payload.uid))
    return and_(available, or_(
        Cam.ownuser == payload.uid,
        and_(Cam.enabled == 1, invitation),
    ))


def _can_manage(cam: Cam, payload: TokenPayload) -> bool:
    return payload.role == "admin" or cam.ownuser == payload.uid


def _serialize(cam: Cam, payload: TokenPayload) -> dict:
    activity = dict(last_used=cam.last_used, last_used_by=cam.last_used_by,
                    last_watched=cam.last_watched, last_watched_by=cam.last_watched_by)
    if payload.role == "admin" or cam.ownuser == payload.uid:
        return CamOutFull(
            id=cam.id,
            owner=cam.ownuser,
            name=cam.name,
            enabled=cam.enabled,
            notify=cam.notify,
            protocol=cam.proto,
            address=cam.addr,
            port=cam.port,
            path=cam.path,
            username=cam.username,
            password=cam.password,
            control_protocol=cam.control_proto,
            control_address=cam.control_addr,
            control_port=cam.control_port,
            control_username=cam.control_username,
            control_password=cam.control_password,
            record=cam.record or 0,
            record_type=cam.record_type,
            record_metadata=cam.record_meta,
            onvif_enabled=cam.onvif_enabled,
            onvif_snapshot_enabled=cam.onvif_snapshot_enabled,
            onvif_ptz_enabled=cam.onvif_ptz_enabled,
            updated_at=cam.updated_at,
            added_at=cam.added_at,
            **activity,
        ).model_dump()
    return CamOutRestricted(
        id=cam.id,
        owner=cam.ownuser,
        name=cam.name,
        enabled=cam.enabled,
        protocol=cam.proto,
        address=cam.addr,
        port=cam.port,
        path=cam.path,
        control_protocol=cam.control_proto,
        onvif_enabled=cam.onvif_enabled,
        onvif_snapshot_enabled=cam.onvif_snapshot_enabled,
        onvif_ptz_enabled=cam.onvif_ptz_enabled,
        record=cam.record or 0,
        record_type=cam.record_type,
        updated_at=cam.updated_at,
        added_at=cam.added_at,
        **activity,
    ).model_dump()


async def _get_visible_cam(
    id: int, payload: TokenPayload, db: AsyncSession, *, allow_connection: bool = False,
) -> Cam:
    stmt = select(Cam).where(Cam.id == id)
    condition = _visibility_where(payload, allow_connection=allow_connection)
    if condition is not None:
        stmt = stmt.where(condition)
    cam = (await db.execute(stmt)).scalar_one_or_none()
    if cam is None:
        raise AppError(OBJECT_NOT_FOUND, "Camera not found")
    return cam


async def _get_cam_for_access(
    id: int, ctx: AccessContext, db: AsyncSession, *, allow_connection: bool = False,
) -> Cam:
    """Normal-token access is still subject to ownership/invitation visibility;
    a share token already proves scoped access to this exact cam, so it skips that check."""
    if ctx.payload is not None:
        return await _get_visible_cam(id, ctx.payload, db, allow_connection=allow_connection)
    cam = (await db.execute(select(Cam).where(Cam.id == id, or_(
        Cam.connection_resource_id.is_(None), exists(
            select(ConnectionResource.id).join(Connection, Connection.id == ConnectionResource.connection_id).where(
                ConnectionResource.id == Cam.connection_resource_id,
                ConnectionResource.available == 1, Connection.enabled == 1, Cam.enabled == 1,
            )
        )
    )))).scalar_one_or_none()
    if cam is None:
        raise AppError(OBJECT_NOT_FOUND, "Camera not found")
    return cam


def _connection_viewer(cam: Cam, ctx: AccessContext) -> TokenPayload | None:
    if cam.connection_resource_id is not None and ctx.payload is not None and not _can_manage(cam, ctx.payload):
        return ctx.payload
    return None


async def _wait_until_view_access_ends(cam_id: int, payload: TokenPayload) -> None:
    """Revalidate a long-lived guest stream after an invitation or connection changes."""
    stmt = select(Cam.id).where(Cam.id == cam_id, _visibility_where(payload, allow_connection=True))
    while True:
        await asyncio.sleep(_VIEWER_RECHECK_SECONDS)
        try:
            async with asyncio.timeout(_VIEWER_QUERY_TIMEOUT_SECONDS), db_session.AsyncSessionLocal() as db:
                if await db.scalar(stmt) is None:
                    return
        except Exception:
            logger.warning("Cannot revalidate live access to camera %s", cam_id, exc_info=True)
            return


_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}

# Intentionally allow shared caches to reuse media for the full TTL after access changes.
_LONG_CACHE_SECONDS = 24 * 24 * 60 * 60  # 24 дня
_LONG_CACHE_HEADERS = {"Cache-Control": f"public, max-age={_LONG_CACHE_SECONDS}"}


