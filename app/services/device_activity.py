"""Best-effort device activity recording, separate from control and streaming."""
import asyncio
from collections import OrderedDict
import logging
import time

from sqlalchemy import or_, select, update

from app.db import session as db_session
from app.deps.auth import AccessContext
from app.models.cams import Cam
from app.models.switch import Switch
from app.models.user import User

logger = logging.getLogger(__name__)

_HLS_IDLE_SECONDS = 30
_HLS_MAX_VIEWERS = 4096
_hls_viewers: OrderedDict[tuple[int, str, int], float] = OrderedDict()


def actor_id(ctx: AccessContext) -> int | None:
    # The owner of a share link is not the person using it.
    return ctx.payload.uid if ctx.payload is not None else None


async def _record(model, field: str, device_id: int, user_id: int | None) -> bool:
    happened_at = int(time.time())
    previous = getattr(model, field)
    # The account may disappear after authorization but before the activity write.
    actor = select(User.id).where(User.id == user_id).scalar_subquery() if user_id is not None else None
    stmt = (update(model)
            .where(model.id == device_id, or_(previous.is_(None), previous <= happened_at))
            .values({field: happened_at, f"{field}_by": actor}))
    try:
        async with asyncio.timeout(2), db_session.AsyncSessionLocal() as db:
            await db.execute(stmt)
            await db.commit()
        return True
    except Exception:
        # Do not expose a failed telemetry write as a failed physical command;
        # in particular clients must not be encouraged to retry opening a door.
        logger.warning("Could not record %s for %s %d", field, model.__tablename__, device_id, exc_info=True)
        return False


async def cam_used(cam_id: int, user_id: int | None) -> None:
    await _record(Cam, "last_used", cam_id, user_id)


async def switch_used(switch_id: int, user_id: int | None) -> None:
    await _record(Switch, "last_used", switch_id, user_id)


async def cam_watched(cam_id: int, user_id: int | None) -> None:
    await _record(Cam, "last_watched", cam_id, user_id)


async def hls_watched(cam_id: int, ctx: AccessContext) -> None:
    """Record the first successful live segment after inactivity on this worker."""
    if ctx.payload is not None:
        key = (cam_id, "session", ctx.payload.sid)
    elif ctx.share is not None:
        key = (cam_id, "share", ctx.share.sha_id)
    else:
        return
    now = time.monotonic()
    while _hls_viewers and now - next(iter(_hls_viewers.values())) >= _HLS_IDLE_SECONDS:
        _hls_viewers.popitem(last=False)
    active = key in _hls_viewers
    _hls_viewers[key] = now
    _hls_viewers.move_to_end(key)
    if len(_hls_viewers) > _HLS_MAX_VIEWERS:
        _hls_viewers.popitem(last=False)
    if not active and not await _record(Cam, "last_watched", cam_id, actor_id(ctx)):
        if _hls_viewers.get(key) == now:
            _hls_viewers.pop(key, None)
