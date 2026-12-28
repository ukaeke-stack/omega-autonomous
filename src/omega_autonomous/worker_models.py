"""Persistent credentials and least-privilege scopes for worker processes."""

from datetime import datetime

from omega_autonomous.models import Base
from sqlalchemy import JSON, CheckConstraint, DateTime, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column


class WorkerIdentityRecord(Base):
    __tablename__ = "worker_identities"
    __table_args__ = (
        CheckConstraint(
            "max_concurrency >= 1 AND max_concurrency <= 32",
            name="ck_worker_identities_max_concurrency",
        ),
        Index("ix_worker_identities_revoked_at", "revoked_at"),
    )

    worker_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    allowed_task_types: Mapped[list] = mapped_column(JSON, nullable=False)
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_authenticated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
