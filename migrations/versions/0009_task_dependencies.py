"""Add objective plan revisions and prerequisite edges to durable tasks."""

import sqlalchemy as sa
from alembic import op

revision = "0009_task_dependencies"
down_revision = "0008_durable_action_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "objective_plans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("objective_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("planner_id", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="accepted"),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("revision > 0", name="ck_objective_plan_revision_positive"),
        sa.CheckConstraint(
            "status IN ('accepted', 'executing', 'completed', 'failed')",
            name="ck_objective_plan_status",
        ),
        sa.ForeignKeyConstraint(["objective_id"], ["objectives.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("objective_id", "revision", name="uq_objective_plan_revision"),
    )
    op.create_index(
        "ix_objective_plans_objective_created",
        "objective_plans",
        ["objective_id", "created_at"],
    )
    op.create_table(
        "task_dependencies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dependent_task_id", sa.Uuid(), nullable=False),
        sa.Column("prerequisite_task_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "dependent_task_id <> prerequisite_task_id",
            name="ck_task_dependency_not_self",
        ),
        sa.ForeignKeyConstraint(
            ["dependent_task_id"], ["tasks.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["prerequisite_task_id"], ["tasks.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "dependent_task_id",
            "prerequisite_task_id",
            name="uq_task_dependency_edge",
        ),
    )
    op.create_index(
        "ix_task_dependencies_prerequisite",
        "task_dependencies",
        ["prerequisite_task_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_task_dependencies_prerequisite", table_name="task_dependencies")
    op.drop_table("task_dependencies")
    op.drop_index("ix_objective_plans_objective_created", table_name="objective_plans")
    op.drop_table("objective_plans")
