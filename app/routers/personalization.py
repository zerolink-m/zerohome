"""Per-account favorites and tile ordering; neither grants device access."""
import time

from fastapi import APIRouter, Depends
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.codes import OBJECT_NOT_FOUND, VALIDATION_ERROR
from app.core.errors import AppError
from app.core.rate_limit import rate_limit
from app.core.response import created, deleted, edited, single
from app.core.security import TokenPayload
from app.db.session import get_db
from app.deps.auth import require_access
from app.deps.request_body import SingleBody, single_body
from app.models.cams import Cam
from app.models.connection import Connection
from app.models.personalization import Favorite, UserTileLayout
from app.models.switch import Switch
from app.models.user import User
from app.routers import connections, switches
from app.routers.cams import _common as cams
from app.schemas.personalization import (
    FavoriteCreate, FavoriteOrder, FavoriteOut, TileArea, TileAreaOut, TileLayoutOut, TileLayoutUpdate,
)

router = APIRouter(prefix="/v1", tags=["personalization"])
_READ = Depends(rate_limit("personalization_read", capacity=60, per_minute=60))
_WRITE = Depends(rate_limit("personalization_write", capacity=30, per_minute=30))
_HOME_TILES = ("cams", "switches", "connections")
_AREAS = ("home", *_HOME_TILES)


def _visible_ids(area: str, payload: TokenPayload):
    if area == "cams":
        return select(Cam.id).where(cams._visibility_where(payload, allow_connection=True)), Cam.id, "cam"
    if area == "switches":
        return select(Switch.id).where(switches._visibility_where(payload, allow_connection=True)), Switch.id, "switch"
    stmt = select(Connection.id)
    condition = connections._visibility_where(payload)
    return (stmt.where(condition) if condition is not None else stmt), Connection.id, "connection"


def _visible_favorites(payload: TokenPayload):
    return select(Favorite).where(Favorite.user_id == payload.uid, or_(*(
        and_(Favorite.device_type == area, Favorite.device_id.in_(_visible_ids(area, payload)[0]))
        for area in ("cams", "switches")
    )))


def _favorite(row: Favorite) -> dict:
    return FavoriteOut.model_validate(row, from_attributes=True).model_dump()


async def _lock_user(db: AsyncSession, user_id: int) -> None:
    # Start a fresh MySQL snapshot after the authentication reads and serialize
    # appends/reorders for the same account across API nodes.
    await db.rollback()
    if await db.scalar(select(User.id).where(User.id == user_id).with_for_update()) is None:
        raise AppError(OBJECT_NOT_FOUND, "Пользователь не найден")


@router.get("/favorites", dependencies=[_READ])
async def list_favorites(payload: TokenPayload = Depends(require_access), db: AsyncSession = Depends(get_db)):
    rows = await db.scalars(_visible_favorites(payload).order_by(Favorite.position, Favorite.id))
    return single("favorites", [_favorite(row) for row in rows])


@router.post("/favorites", dependencies=[_WRITE])
async def add_favorite(
    body: SingleBody[FavoriteCreate] = Depends(single_body("favorite", FavoriteCreate)),
    payload: TokenPayload = Depends(require_access), db: AsyncSession = Depends(get_db),
):
    await _lock_user(db, payload.uid)
    area, device_id = body.obj.device_type, body.obj.device_id
    stmt, id_column, _ = _visible_ids(area, payload)
    if await db.scalar(stmt.where(id_column == device_id)) is None:
        raise AppError(OBJECT_NOT_FOUND, "Устройство недоступно")
    own = select(Favorite).where(Favorite.user_id == payload.uid)
    row = await db.scalar(own.where(Favorite.device_type == area, Favorite.device_id == device_id))
    if row is not None:
        return single("favorite", _favorite(row))
    position = await db.scalar(select(func.max(Favorite.position)).where(Favorite.user_id == payload.uid))
    row = Favorite(user_id=payload.uid, device_type=area, device_id=device_id,
                   position=(position or 0) + 1, added_at=int(time.time()))
    db.add(row)
    await db.flush()
    result = _favorite(row)
    await db.commit()
    return created("favorite", result)


@router.put("/favorites/order", dependencies=[_WRITE])
async def order_favorites(
    body: SingleBody[FavoriteOrder] = Depends(single_body("favorite_order", FavoriteOrder)),
    payload: TokenPayload = Depends(require_access), db: AsyncSession = Depends(get_db),
):
    await _lock_user(db, payload.uid)
    rows = (await db.scalars(select(Favorite).where(Favorite.user_id == payload.uid)
                           .order_by(Favorite.position, Favorite.id))).all()
    visible = {row.id: row for row in await db.scalars(_visible_favorites(payload))}
    requested = body.obj.ids
    if not set(requested).issubset(visible):
        raise AppError(OBJECT_NOT_FOUND, "Запись избранного недоступна")
    first = set(requested)
    ordered = [visible[favorite_id] for favorite_id in requested] + [row for row in rows if row.id not in first]
    for i, row in enumerate(ordered, 1):
        row.position = i
    result = [_favorite(row) for row in ordered if row.id in visible]
    await db.commit()
    return edited("favorites", result)


@router.delete("/favorites/{id}", dependencies=[_WRITE])
async def delete_favorite(id: int, payload: TokenPayload = Depends(require_access), db: AsyncSession = Depends(get_db)):
    await _lock_user(db, payload.uid)
    row = await db.scalar(select(Favorite).where(Favorite.id == id, Favorite.user_id == payload.uid))
    if row is None:
        raise AppError(OBJECT_NOT_FOUND, "Запись избранного не найдена")
    await db.delete(row)
    await db.commit()
    return deleted("favorite", {"id": id})


async def _allowed_tiles(area: TileArea, tiles: list[str], payload: TokenPayload, db: AsyncSession) -> set[str]:
    if area == "home":
        return set(tiles).intersection(_HOME_TILES)
    stmt, id_column, prefix = _visible_ids(area, payload)
    candidates = set()
    for key in tiles:
        kind, _, raw_id = key.partition(":")
        if kind == prefix and len(raw_id) <= 10 and raw_id.isascii() and raw_id.isdecimal():
            id_ = int(raw_id)
            if 0 < id_ <= 2_147_483_647 and raw_id == str(id_):
                candidates.add(id_)
    if not candidates:
        return set()
    return {f"{prefix}:{id_}" for id_ in await db.scalars(stmt.where(id_column.in_(candidates)))}


@router.get("/tile-layout", dependencies=[_READ])
async def get_tile_layout(payload: TokenPayload = Depends(require_access), db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(UserTileLayout).where(UserTileLayout.user_id == payload.uid)
                           .order_by(UserTileLayout.position, UserTileLayout.tile_key))).all()
    data = {area: [] for area in _AREAS}
    for row in rows:
        data[row.area].append(row.tile_key)
    for area, tiles in data.items():
        if tiles:
            allowed = await _allowed_tiles(area, tiles, payload, db)
            data[area] = [tile for tile in tiles if tile in allowed]
    return single("tile_layout", TileLayoutOut(**data).model_dump())


@router.put("/tile-layout/{area}", dependencies=[_WRITE])
async def put_tile_layout(
    area: TileArea,
    body: SingleBody[TileLayoutUpdate] = Depends(single_body("tile_layout", TileLayoutUpdate)),
    payload: TokenPayload = Depends(require_access), db: AsyncSession = Depends(get_db),
):
    await _lock_user(db, payload.uid)
    tiles = body.obj.tiles
    scope = (UserTileLayout.user_id == payload.uid, UserTileLayout.area == area)
    if not tiles:
        # An empty payload explicitly resets the entire area, including hidden tiles.
        await db.execute(delete(UserTileLayout).where(*scope))
    else:
        rows = (await db.scalars(select(UserTileLayout).where(*scope))).all()
        entries = {row.tile_key: row for row in rows}
        allowed = await _allowed_tiles(area, list(set(tiles) | entries.keys()), payload, db)
        if not set(tiles).issubset(allowed):
            raise AppError(VALIDATION_ERROR, "Плитка недоступна или принадлежит другой области")
        hidden_positions = {row.position for row in rows if row.tile_key not in allowed}
        requested = set(tiles)
        for row in rows:
            if row.tile_key in allowed and row.tile_key not in requested:
                await db.delete(row)
        position = 1
        for key in tiles:
            while position in hidden_positions:
                position += 1
            row = entries.get(key)
            if row is None:
                db.add(UserTileLayout(user_id=payload.uid, area=area, tile_key=key, position=position))
            else:
                row.position = position
            position += 1
    await db.commit()
    return edited("tile_layout", TileAreaOut(area=area, tiles=tiles).model_dump())
