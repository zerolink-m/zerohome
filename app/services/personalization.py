"""Clean polymorphic personalization references on permanent device deletion."""
from collections.abc import Iterable

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.personalization import Favorite, UserTileLayout

_TILE_PREFIX = {"cams": "cam", "switches": "switch", "connections": "connection"}


async def remove_device_preferences(db: AsyncSession, area: str, device_ids: Iterable[int]) -> None:
    ids = list(device_ids)
    if not ids:
        return
    if area != "connections":
        await db.execute(delete(Favorite).where(Favorite.device_type == area, Favorite.device_id.in_(ids)))
    prefix = _TILE_PREFIX[area]
    await db.execute(delete(UserTileLayout).where(UserTileLayout.area == area,
                                                  UserTileLayout.tile_key.in_([f"{prefix}:{id_}" for id_ in ids])))
