"""Persist personal favorites and tile layout."""

import re

import sqlalchemy as sa
from alembic import op

revision = "49000_user_personalization"
down_revision = "48900_connection_invitations"
branch_labels = None
depends_on = None

_FAVORITE_TYPES = "device_type IN ('cams', 'switches')"
_LAYOUT_AREAS = "area IN ('home', 'cams', 'switches', 'connections')"


def _check_sql(sql):
    sql = re.sub(r"_[a-z0-9]+(?=')", "", sql.lower())  # MySQL adds charset introducers.
    return "".join(sql.replace("`", "").split()).strip("()")


def _ensure_table(name, columns, pk, check, *, unique=None):
    # MySQL commits DDL independently of Alembic's version update. On a retry,
    # skip completed steps, but don't silently accept an incompatible table.
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    check_name, condition = check
    if inspector is None or not inspector.has_table(name):
        constraints = [sa.CheckConstraint(condition, name=check_name)]
        if unique is not None:
            index_name, fields = unique
            constraints.append(sa.UniqueConstraint(*fields, name=index_name))
        op.create_table(name, *columns, *constraints)
        return

    reflected = {column["name"]: column for column in inspector.get_columns(name)}
    checks = {c["name"]: _check_sql(c["sqltext"]) for c in inspector.get_check_constraints(name)}
    valid = (
        set(reflected) == {column.name for column in columns}
        and all(
            isinstance(reflected[column.name]["type"], type(column.type))
            and getattr(reflected[column.name]["type"], "length", None) == getattr(column.type, "length", None)
            and reflected[column.name]["nullable"] == column.nullable
            for column in columns
        )
        and inspector.get_pk_constraint(name)["constrained_columns"] == pk
        and checks.get(check_name) == _check_sql(condition)
        and any(
            fk["constrained_columns"] == ["user_id"] and fk["referred_table"] == "users"
            and fk["referred_columns"] == ["id"] and fk["options"].get("ondelete", "").upper() == "CASCADE"
            for fk in inspector.get_foreign_keys(name)
        )
    )
    if unique is not None:
        index_name, fields = unique
        valid = valid and any(
            u["name"] == index_name and u["column_names"] == fields
            for u in inspector.get_unique_constraints(name)
        )
    if not valid:
        raise RuntimeError(f"Existing {name} has an unexpected definition; cannot resume revision {revision}")


def _ensure_index(name, table, fields):
    if not op.get_context().as_sql:
        for index in sa.inspect(op.get_bind()).get_indexes(table):
            if index["name"] == name:
                if index["column_names"] != fields or index["unique"]:
                    raise RuntimeError(f"Existing {name} has an unexpected definition; cannot resume revision {revision}")
                return
    op.create_index(name, table, fields)


def upgrade() -> None:
    _ensure_table(
        "favorites",
        [
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("device_type", sa.String(16), nullable=False),
            sa.Column("device_id", sa.Integer(), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False),
            sa.Column("added_at", sa.BigInteger(), nullable=False),
        ],
        ["id"], ("ck_favorites_device_type", _FAVORITE_TYPES),
        unique=("uq_favorites_user_device", ["user_id", "device_type", "device_id"]),
    )
    _ensure_index("ix_favorites_device", "favorites", ["device_type", "device_id"])
    _ensure_table(
        "user_tile_layout",
        [
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("area", sa.String(16), primary_key=True),
            sa.Column("tile_key", sa.String(32), primary_key=True),
            sa.Column("position", sa.Integer(), nullable=False),
        ],
        ["user_id", "area", "tile_key"], ("ck_user_tile_layout_area", _LAYOUT_AREAS),
    )
    _ensure_index("ix_user_tile_layout_tile", "user_tile_layout", ["area", "tile_key"])


def downgrade() -> None:
    op.drop_table("user_tile_layout")
    op.drop_table("favorites")
