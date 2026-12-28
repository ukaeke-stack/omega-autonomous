"""Store complete append-only snapshots of agent definitions."""

from uuid import uuid4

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
            name="ck_agent_definition_version_history_positive",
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

    bind = op.get_bind()
    definitions = sa.table(
        "agent_definitions",
        sa.column("agent_id", sa.String),
        sa.column("version", sa.Integer),
        sa.column("display_name", sa.String),
        sa.column("description", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("task_types", sa.JSON),
        sa.column("max_concurrency", sa.Integer),
        sa.column("max_attempts", sa.Integer),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    audit_events = sa.table(
        "audit_events",
        sa.column("actor", sa.String),
        sa.column("event_type", sa.String),
        sa.column("resource_type", sa.String),
        sa.column("resource_id", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    history = sa.table(
        "agent_definition_versions",
        sa.column("id", sa.Uuid()),
        sa.column("agent_id", sa.String),
        sa.column("version", sa.Integer),
        sa.column("display_name", sa.String),
        sa.column("description", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("task_types", sa.JSON),
        sa.column("max_concurrency", sa.Integer),
        sa.column("max_attempts", sa.Integer),
        sa.column("actor_id", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    for definition in bind.execute(sa.select(definitions)).mappings():
        actor = bind.execute(
            sa.select(audit_events.c.actor)
            .where(
                audit_events.c.resource_type == "agent",
                audit_events.c.resource_id == definition["agent_id"],
                audit_events.c.event_type.in_(["agent.registered", "agent.definition_updated"]),
            )
            .order_by(audit_events.c.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        actor_id = actor.removeprefix("operator:") if actor else "migration"
        op.bulk_insert(
            history,
            [{
                "id": uuid4(),
                "agent_id": definition["agent_id"],
                "version": definition["version"],
                "display_name": definition["display_name"],
                "description": definition["description"],
                "enabled": definition["enabled"],
                "task_types": definition["task_types"],
                "max_concurrency": definition["max_concurrency"],
                "max_attempts": definition["max_attempts"],
                "actor_id": actor_id,
                "created_at": definition["updated_at"],
            }],
        )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            """
            CREATE FUNCTION reject_agent_definition_version_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'agent definition history is append-only';
            END;
            $$;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_agent_definition_versions_immutable
            BEFORE UPDATE OR DELETE ON agent_definition_versions
            FOR EACH ROW EXECUTE FUNCTION reject_agent_definition_version_mutation()
            """
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS trg_agent_definition_versions_immutable "
            "ON agent_definition_versions"
        )
        op.execute("DROP FUNCTION IF EXISTS reject_agent_definition_version_mutation()")
    op.drop_index(
        "ix_agent_definition_versions_agent",
        table_name="agent_definition_versions",
    )
    op.drop_table("agent_definition_versions")
