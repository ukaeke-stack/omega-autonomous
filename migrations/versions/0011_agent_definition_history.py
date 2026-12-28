"""Store complete append-only snapshots of agent definitions."""

import sqlalchemy as sa
from alembic import op

revision = "0011_agent_definition_history"
down_revision = "0010_persistent_agent_catalogue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_definition_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("task_types", sa.JSON(), nullable=False),
        sa.Column("max_concurrency", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "version > 0",
            name="ck_agent_definition_history_positive",
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agent_definitions.agent_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "agent_id",
            "version",
            name="uq_agent_definition_versions_agent_version",
        ),
    )
    op.create_index(
        "ix_agent_definition_versions_agent",
        "agent_definition_versions",
        ["agent_id", "version"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_agent_definition_versions_agent",
        table_name="agent_definition_versions",
    )
    op.drop_table("agent_definition_versions")
