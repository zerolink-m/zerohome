from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Favorite(Base):
    __tablename__ = "favorites"
    __table_args__ = (
        UniqueConstraint("user_id", "device_type", "device_id", name="uq_favorites_user_device"),
        CheckConstraint("device_type IN ('cams', 'switches')", name="ck_favorites_device_type"),
        Index("ix_favorites_device", "device_type", "device_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    device_type: Mapped[str] = mapped_column(String(16), nullable=False)
    device_id: Mapped[int] = mapped_column(Integer, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    added_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class UserTileLayout(Base):
    __tablename__ = "user_tile_layout"
    __table_args__ = (
        CheckConstraint("area IN ('home', 'cams', 'switches', 'connections')", name="ck_user_tile_layout_area"),
        Index("ix_user_tile_layout_tile", "area", "tile_key"),
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    area: Mapped[str] = mapped_column(String(16), primary_key=True)
    tile_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
