"""Persistent, versioned agent catalogue records."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Boolean,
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


class AgentDefinitionRecord(Base):
    """Current approved configuration for one logical agent identity."""

    __tablename__ = "agent_definitions"
    __table_args__ = (
        CheckConstraint("version > 0", name="ck_agent_definition_version_positive"),
        CheckConstraint(
            "max_concurrency BETWEEN 1 AND 32",
            name="ck_agent_definition_concurrency_bounds",
        ),
        CheckConstraint(
            "max_attempts BETWEEN 1 AND 10",
            name="ck_agent_definition_attempt_bounds",
        ),
        Index("ix_agent_definitions_enabled", "enabled"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    task_types: Mapped[list] = mapped_column(JSON, nullable=False)
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AgentDefinitionVersionRecord(Base):
    """Append-only snapshot of one persisted agent definition version."""

    __tablename__ = "agent_definition_versions"
    __table_args__ = (
        CheckConstraint("version > 0", name="ck_agent_definition_version_history_positive"),
        Index("ix_agent_definition_versions_agent", "agent_id", "version"),
        UniqueConstraint(
            "agent_id", "version", name="uq_agent_definition_versions_agent_version"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    agent_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("agent_definitions.agent_id", ondelete="RESTRICT"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    task_types: Mapped[list] = mapped_column(JSON, nullable=False)
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
