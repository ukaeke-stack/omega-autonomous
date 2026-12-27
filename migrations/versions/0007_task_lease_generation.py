"""Add monotonic task lease generations for stale-worker fencing."""

import sqlalchemy as sa
from alembic import op

revision = "0007_task_lease_generation"
down_revision = "0006_task_verification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("lease_generation", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("tasks", "lease_generation")
