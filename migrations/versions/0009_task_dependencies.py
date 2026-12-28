"""Add prerequisite edges to durable tasks."""

import sqlalchemy as sa
from alembic import op

revision = "0009_task_dependencies"
down_revision = "0008_durable_action_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
