"""Persist manual motion control and the lease owner's reported state."""

import sqlalchemy as sa
from alembic import op

revision = "48700_cluster_motion_control"
down_revision = "48600_ufanet_camera_protocol"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("cams", sa.Column("motion_paused", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("assignments", sa.Column("motion_active", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("assignments", "motion_active")
    op.drop_column("cams", "motion_paused")
