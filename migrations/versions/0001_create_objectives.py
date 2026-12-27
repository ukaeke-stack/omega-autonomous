"""Create objectives table."""

import sqlalchemy as sa
from alembic import op

revision = "0001_create_objectives"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "objectives",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("description", sa.String(length=4000), nullable=False),
        sa.Column("requested_by", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_objectives_created_at", "objectives", ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_objectives_created_at", table_name="objectives")
    op.drop_table("objectives")
