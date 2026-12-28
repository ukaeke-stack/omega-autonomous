"""Persist versioned agent definitions and planning capabilities."""

import sqlalchemy as sa
from alembic import op

revision = "0010_persistent_agent_catalogue"
down_revision = "0009_task_dependencies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_definitions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("task_types", sa.JSON(), nullable=False),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("version > 0", name="ck_agent_definition_version_positive"),
        sa.CheckConstraint(
            "max_concurrency BETWEEN 1 AND 32",
            name="ck_agent_definition_concurrency_bounds",
        ),
        sa.CheckConstraint(
            "max_attempts BETWEEN 1 AND 10",
            name="ck_agent_definition_attempt_bounds",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_id", name="uq_agent_definitions_agent_id"),
    )
    op.create_index("ix_agent_definitions_enabled", "agent_definitions", ["enabled"])


def downgrade() -> None:
    op.drop_index("ix_agent_definitions_enabled", table_name="agent_definitions")
    op.drop_table("agent_definitions")
