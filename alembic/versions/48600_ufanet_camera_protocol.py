"""Backfill the protocol of cameras imported from Ufanet Smart Home."""

import sqlalchemy as sa
from alembic import op

revision = "48600_ufanet_camera_protocol"
down_revision = "48500_motion_cooldown"
branch_labels = None
depends_on = None

_PROTOCOL = "ufanet-smart-home"
_cams = sa.table("cams", sa.column("connection_resource_id", sa.Integer), sa.column("protocol", sa.String))
_resources = sa.table(
    "connection_resources", sa.column("id", sa.Integer),
    sa.column("connection_id", sa.Integer), sa.column("resource_type", sa.String),
)
_connections = sa.table("connections", sa.column("id", sa.Integer), sa.column("provider", sa.String))


def _exact(column, value):
    # MySQL's default text collation may ignore case and trailing spaces.
    return sa.cast(column, sa.LargeBinary) == sa.cast(sa.literal(value), sa.LargeBinary)


def _imported_ufanet_camera():
    resources = sa.select(_resources.c.id).join(
        _connections, _resources.c.connection_id == _connections.c.id,
    ).where(_exact(_resources.c.resource_type, "camera"), _exact(_connections.c.provider, _PROTOCOL))
    return _cams.c.connection_resource_id.in_(resources)


def upgrade() -> None:
    op.execute(_cams.update().where(_imported_ufanet_camera(), _cams.c.protocol.is_(None)).values(protocol=_PROTOCOL))


def downgrade() -> None:
    op.execute(_cams.update().where(_imported_ufanet_camera(), _exact(_cams.c.protocol, _PROTOCOL)).values(protocol=None))
