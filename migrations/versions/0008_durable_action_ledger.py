"""Create durable ledger for external actions."""

import sqlalchemy as sa
from alembic import op

revision = "0008_durable_action_ledger"
down_revision = "0007_task_lease_generation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "actions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("action_key", sa.String(length=200), nullable=False),
        sa.Column("provider", sa.String(length=100), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("provider_idempotency_key", sa.String(length=250), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="prepared"),
        sa.Column("lease_owner", sa.String(length=200), nullable=True),
        sa.Column("lease_generation", sa.Integer(), nullable=True),
        sa.Column("outcome", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('prepared', 'executing', 'completed', 'failed', 'unknown')",
            name="ck_actions_status",
        ),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", "action_key", name="uq_actions_task_action_key"),
    )
    op.create_index("ix_actions_task_status", "actions", ["task_id", "status"])
    op.create_index("ix_actions_recovery", "actions", ["status", "updated_at"])


def downgrade() -> None:
    op.drop_index("ix_actions_recovery", table_name="actions")
    op.drop_index("ix_actions_task_status", table_name="actions")
    op.drop_table("actions")
