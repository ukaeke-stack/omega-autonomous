"""Add generation fencing to outbox dispatcher leases."""

import sqlalchemy as sa
from alembic import op

revision = "0008_outbox_lease_generation"
down_revision = "0007_task_lease_generation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "outbox_events",
        sa.Column("lease_generation", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("outbox_events", "lease_generation")
