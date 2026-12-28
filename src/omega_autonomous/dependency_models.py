"""Task dependency and objective plan persistence models."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from omega_autonomous.models import Base


class ObjectivePlanRecord(Base):
    """Persisted revision snapshot of a validated objective execution plan."""

    __tablename__ = "objective_plans"
    __table_args__ = (
        UniqueConstraint("objective_id", "revision", name="uq_objective_plan_revision"),
        CheckConstraint("revision > 0", name="ck_objective_plan_revision_positive"),
        CheckConstraint(
            "status IN ('accepted', 'executing', 'completed', 'failed')",
            name="ck_objective_plan_status",
        ),
        Index("ix_objective_plans_objective_created", "objective_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    objective_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("objectives.id", ondelete="RESTRICT"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    planner_id: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="accepted")
    plan: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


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
