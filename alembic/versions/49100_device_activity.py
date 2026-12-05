"""Add nullable last-use and last-live-view fields to devices."""

import sqlalchemy as sa
from alembic import op

revision = "49100_device_activity"
down_revision = "49000_user_personalization"
branch_labels = None
depends_on = None

_FIELDS = {"cams": ("last_used", "last_watched"), "switches": ("last_used",)}


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    for table, fields in _FIELDS.items():
        columns = {c["name"]: c for c in inspector.get_columns(table)} if inspector else {}
        fks = {fk["name"]: fk for fk in inspector.get_foreign_keys(table)} if inspector else {}
        for field in fields:
            actor = f"{field}_by"
            for name, kind in ((field, sa.BigInteger), (actor, sa.Integer)):
                existing = columns.get(name)
                if existing is None:
                    op.add_column(table, sa.Column(name, kind(), nullable=True))
                elif not isinstance(existing["type"], kind) or not existing["nullable"]:
                    raise RuntimeError(f"Unexpected definition for {table}.{name}")
            name = f"fk_{table}_{actor}"
            fk = fks.get(name)
            if fk is None:
                op.create_foreign_key(name, table, "users", [actor], ["id"], ondelete="SET NULL")
            elif (fk["constrained_columns"] != [actor] or fk["referred_table"] != "users"
                  or fk["referred_columns"] != ["id"] or fk["options"].get("ondelete", "").upper() != "SET NULL"):
                raise RuntimeError(f"Unexpected definition for {name}")


def downgrade() -> None:
    for table, fields in reversed(tuple(_FIELDS.items())):
        for field in reversed(fields):
            actor = f"{field}_by"
            op.drop_constraint(f"fk_{table}_{actor}", table, type_="foreignkey")
            op.drop_column(table, actor)
            op.drop_column(table, field)
