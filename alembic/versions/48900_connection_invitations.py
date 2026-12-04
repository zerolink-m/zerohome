"""Extend invitations to connections and bind accepted access to a user."""

import sqlalchemy as sa
from alembic import op


revision = "48900_connection_invitations"
down_revision = "48800_cluster_rebalance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE invitations "
        "MODIFY COLUMN device_type ENUM('cams', 'switches', 'connections') NOT NULL"
    )
    op.add_column("invitations", sa.Column("recipient_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_invitations_recipient", "invitations", "users", ["recipient_id"], ["id"], ondelete="CASCADE",
    )
    op.create_unique_constraint(
        "uq_invitations_device_recipient", "invitations", ["device_type", "device_id", "recipient_id"],
    )


def downgrade() -> None:
    op.execute("DELETE FROM invitations WHERE device_type = 'connections'")
    op.drop_constraint("uq_invitations_device_recipient", "invitations", type_="unique")
    op.drop_constraint("fk_invitations_recipient", "invitations", type_="foreignkey")
    op.drop_column("invitations", "recipient_id")
    op.execute("ALTER TABLE invitations MODIFY COLUMN device_type ENUM('cams', 'switches') NOT NULL")
