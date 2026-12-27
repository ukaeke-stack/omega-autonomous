"""Add independent task verification records and worker attribution."""

import sqlalchemy as sa
from alembic import op

revision = "0006_task_verification"
down_revision = "0005_create_outbox_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("completed_by", sa.String(length=200), nullable=True))
    op.create_table(
        "verification_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("verifier_id", sa.String(length=200), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("checks", sa.JSON(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_verification_task_created",
        "verification_records",
        ["task_id", "created_at"],
        unique=False,
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION reject_verification_record_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'verification_records are append-only';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER verification_records_append_only
        BEFORE UPDATE OR DELETE ON verification_records
        FOR EACH ROW EXECUTE FUNCTION reject_verification_record_mutation();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS verification_records_append_only ON verification_records")
    op.execute("DROP FUNCTION IF EXISTS reject_verification_record_mutation()")
    op.drop_index("ix_verification_task_created", table_name="verification_records")
    op.drop_table("verification_records")
    op.drop_column("tasks", "completed_by")
