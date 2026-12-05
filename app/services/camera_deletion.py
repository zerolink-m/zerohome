"""Shared database deletion and post-commit cleanup for cameras."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.cams import Cam
from app.models.invitation import Invitation
from app.models.sharing import Sharing
from app.services import hls_manager, motion_lifecycle, onvif_client, stream_manager
from app.services.ingest import lifecycle as ingest
from app.services.personalization import remove_device_preferences


async def delete_camera(cam: Cam, db: AsyncSession) -> None:
    await db.execute(
        Invitation.__table__.delete().where(Invitation.device_type == "cams", Invitation.device_id == cam.id)
    )
    await db.execute(
        Sharing.__table__.delete().where(Sharing.device_type == "cams", Sharing.device_id == cam.id)
    )
    await remove_device_preferences(db, "cams", [cam.id])
    await db.delete(cam)


async def cleanup_camera(cam_id: int) -> None:
    await ingest.on_cam_deleted(cam_id)
    await motion_lifecycle.on_cam_deleted(cam_id)
    await stream_manager.stop(cam_id)
    if settings.HLS_ENABLED:
        await hls_manager.stop(cam_id)
    onvif_client.invalidate(cam_id)
