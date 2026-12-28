"""Task dependency persistence for validated execution plans."""

from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, ForeignKey, Index, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from omega_autonomous.models import Base, TaskRecord


class TaskDependencyRecord(Base):
    """A directed prerequisite edge: dependent waits for prerequisite verification."""

    __tablename__ = "task_dependencies"
    __table_args__ = (
        UniqueConstraint(
            "dependent_task_id", "prerequisite_task_id", name="uq_task_dependency_edge"
        ),
        CheckConstraint(
            "dependent_task_id <> prerequisite_task_id", name="ck_task_dependency_not_self"
        ),
        Index("ix_task_dependencies_prerequisite", "prerequisite_task_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    dependent_task_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    prerequisite_task_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id", ondelete="RESTRICT"), nullable=False
    )


# Import at the end of models.py would create a circular import; this module is
# imported by orchestration and task_queue before Base.metadata.create_all().
