"""Persist camera handoff reservations and transaction locks."""

import sqlalchemy as sa
from alembic import op

revision = "48800_cluster_rebalance"
down_revision = "48700_cluster_motion_control"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("assignments", sa.Column("transfer_node_id", sa.String(64), nullable=True))
    op.add_column("assignments", sa.Column("transfer_expires_at", sa.BigInteger(), nullable=True))
    locks = op.create_table(
        "camera_assignment_locks",
        sa.Column("function", sa.String(32), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
    )
    op.bulk_insert(locks, [{"function": name, "sequence": 0} for name in ("ingest", "motion")])


def downgrade():
    op.drop_table("camera_assignment_locks")
    op.drop_column("assignments", "transfer_expires_at")
    op.drop_column("assignments", "transfer_node_id")
