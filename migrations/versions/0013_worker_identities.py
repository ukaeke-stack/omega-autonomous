"""Add individually authenticated and scoped worker identities."""

import sqlalchemy as sa
from alembic import op

revision = "0013_worker_identities"
down_revision = "0012_agent_definition_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worker_identities",
        sa.Column("worker_id", sa.String(length=64), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("allowed_task_types", sa.JSON(), nullable=False),
        sa.Column("max_concurrency", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("last_authenticated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "max_concurrency >= 1 AND max_concurrency <= 32",
            name="ck_worker_identities_max_concurrency",
        ),
        sa.PrimaryKeyConstraint("worker_id"),
    )
    op.create_index(
        "ix_worker_identities_revoked_at", "worker_identities", ["revoked_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_worker_identities_revoked_at", table_name="worker_identities")
    op.drop_table("worker_identities")
