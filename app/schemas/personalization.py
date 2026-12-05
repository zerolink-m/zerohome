from typing import Annotated, Literal

from pydantic import Field, field_validator

from app.schemas.base import StrictModel

DeviceType = Literal["cams", "switches"]
TileArea = Literal["home", "cams", "switches", "connections"]
DeviceId = Annotated[int, Field(gt=0, le=2_147_483_647, strict=True)]
TileKey = Annotated[str, Field(min_length=1, max_length=32)]


class FavoriteCreate(StrictModel):
    device_type: DeviceType
    device_id: DeviceId


class FavoriteOut(FavoriteCreate):
    id: int
    position: int
    added_at: int


class FavoriteOrder(StrictModel):
    ids: list[DeviceId] = Field(max_length=1000)

    @field_validator("ids")
    @classmethod
    def unique_ids(cls, ids: list[int]) -> list[int]:
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate favorite IDs")
        return ids


class TileLayoutUpdate(StrictModel):
    tiles: list[TileKey] = Field(max_length=1000)

    @field_validator("tiles")
    @classmethod
    def unique_tiles(cls, tiles: list[str]) -> list[str]:
        if len(set(tiles)) != len(tiles):
            raise ValueError("Duplicate tile keys")
        return tiles


class TileAreaOut(TileLayoutUpdate):
    area: TileArea


class TileLayoutOut(StrictModel):
    home: list[str]
    cams: list[str]
    switches: list[str]
    connections: list[str]


class FavoritesOut(StrictModel):
    favorites: list[FavoriteOut]
