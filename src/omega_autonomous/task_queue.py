"""Database-backed task claiming and lease operations.

All functions participate in the caller's SQLAlchemy transaction. The caller must
commit or roll back, so task and audit/outbox writes can be made atomic.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from omega_autonomous.dependency_models import TaskDependencyRecord
from omega_autonomous.models import AuditEventRecord, TaskRecord
from omega_autonomous.task_state import TaskStatus
from sqlalchemy import exists, not_, or_, select
from sqlalchemy.orm import Session, aliased


class TaskQueueError(ValueError):
    """Raised when a task cannot be claimed or mutated by the supplied worker."""


def _now(value: datetime | None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Task queue timestamps must be timezone-aware")
    return current


def _validate_worker(worker_id: str) -> None:
    if not worker_id or len(worker_id) > 200 or worker_id.strip() != worker_id:
        raise ValueError(
            "worker_id must contain 1-200 non-whitespace-padded characters"
        )


def _validate_lease_generation(lease_generation: int) -> None:
    if (
        isinstance(lease_generation, bool)
        or not isinstance(lease_generation, int)
        or lease_generation < 1
    ):
        raise ValueError("lease_generation must be a positive integer")


def _record_event(
    session: Session,
    event_type: str,
    actor: str,
    task: TaskRecord,
    details: dict | None = None,
) -> None:
    session.add(
        AuditEventRecord(
            event_type=event_type,
            actor=actor,
            resource_type="task",
            resource_id=str(task.id),
            details={
                "status": task.status,
                "attempt_count": task.attempt_count,
                **(details or {}),
            },
        )
    )


def _deadline_passed(session: Session, task_id: UUID, now: datetime) -> bool:
    statement = select(TaskRecord.id).where(
        TaskRecord.id == task_id,
        TaskRecord.deadline_at.is_not(None),
        TaskRecord.deadline_at <= now,
    )
    return session.scalar(statement) is not None


def claim_tasks(
    session: Session,
    worker_id: str,
    *,
    limit: int = 1,
    lease_seconds: int = 60,
    now: datetime | None = None,
    allowed_task_types: Sequence[str] | None = None,
) -> list[TaskRecord]:
    """Recover expired leases and atomically claim dependency-ready tasks.

    A dependent task is eligible only when every prerequisite is independently
    verified. Failed/cancelled prerequisites terminally fail downstream tasks.
    PostgreSQL uses SELECT FOR UPDATE SKIP LOCKED to avoid duplicate claims.
    """
    _validate_worker(worker_id)
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 1 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 1 and 3600")
    current = _now(now)

    expired_query = select(TaskRecord).where(
        TaskRecord.status == TaskStatus.EXECUTING.value,
        TaskRecord.lease_expires_at.is_not(None),
        TaskRecord.lease_expires_at <= current,
    )
    if allowed_task_types is not None:
        expired_query = expired_query.where(
            TaskRecord.task_type.in_(list(allowed_task_types))
        )
    expired = session.scalars(expired_query.with_for_update(skip_locked=True)).all()
    for task in expired:
        if task.cancellation_requested_at is not None:
            task.status = TaskStatus.CANCELLED.value
            task.error_code = None
            task.error_message = None
        elif _deadline_passed(session, task.id, current):
            task.status = TaskStatus.FAILED.value
            task.error_code = "deadline_exceeded"
            task.error_message = "Task deadline elapsed while its worker lease expired"
        elif task.attempt_count >= task.max_attempts:
            task.status = TaskStatus.FAILED.value
            task.error_code = "lease_expired_max_attempts"
            task.error_message = "Worker lease expired after the maximum attempts"
        else:
            task.status = TaskStatus.ACCEPTED.value
            task.available_at = current
            task.error_code = "worker_lease_expired"
            task.error_message = "Worker lease expired; task returned to the queue"
        task.lease_owner = None
        task.lease_expires_at = None
        task.updated_at = current
        _record_event(
            session,
            "task.lease_expired",
            "task-queue",
            task,
            {"recovery_action": task.status},
        )

    expired_before_start_query = select(TaskRecord).where(
        TaskRecord.status == TaskStatus.ACCEPTED.value,
        TaskRecord.deadline_at.is_not(None),
        TaskRecord.deadline_at <= current,
    )
    if allowed_task_types is not None:
        expired_before_start_query = expired_before_start_query.where(
            TaskRecord.task_type.in_(list(allowed_task_types))
        )
    expired_before_start = session.scalars(
        expired_before_start_query.with_for_update(skip_locked=True)
    ).all()
    for task in expired_before_start:
        task.status = TaskStatus.FAILED.value
        task.error_code = "deadline_exceeded"
        task.error_message = "Task deadline elapsed before execution"
        task.updated_at = current
        _record_event(session, "task.deadline_exceeded", "task-queue", task)

    while True:
        prerequisite = aliased(TaskRecord)
        blocked_query = (
            select(TaskRecord)
            .join(
                TaskDependencyRecord,
                TaskDependencyRecord.dependent_task_id == TaskRecord.id,
            )
            .join(
                prerequisite,
                prerequisite.id == TaskDependencyRecord.prerequisite_task_id,
            )
            .where(
                TaskRecord.status == TaskStatus.ACCEPTED.value,
                prerequisite.status.in_(
                    [TaskStatus.FAILED.value, TaskStatus.CANCELLED.value]
                ),
            )
        )
        if allowed_task_types is not None:
            blocked_query = blocked_query.where(
                TaskRecord.task_type.in_(list(allowed_task_types))
            )
        blocked = (
            session.scalars(blocked_query.with_for_update(skip_locked=True))
            .unique()
            .all()
        )
        if not blocked:
            break
        for task in blocked:
            task.status = TaskStatus.FAILED.value
            task.error_code = "dependency_failed"
            task.error_message = "A prerequisite task failed or was cancelled"
            task.updated_at = current
            _record_event(
                session,
                "task.dependency_failed",
                "task-queue",
                task,
            )
        session.flush()

    prerequisite = aliased(TaskRecord)
    dependency_pending = exists(
        select(TaskDependencyRecord.id)
        .join(
            prerequisite,
            prerequisite.id == TaskDependencyRecord.prerequisite_task_id,
        )
        .where(
            TaskDependencyRecord.dependent_task_id == TaskRecord.id,
            prerequisite.status != TaskStatus.VERIFIED.value,
        )
    )
    ready = session.scalars(
        select(TaskRecord)
        .where(
            TaskRecord.status == TaskStatus.ACCEPTED.value,
            TaskRecord.available_at <= current,
            or_(TaskRecord.deadline_at.is_(None), TaskRecord.deadline_at > current),
            TaskRecord.attempt_count < TaskRecord.max_attempts,
            not_(dependency_pending),
        )
        .order_by(TaskRecord.created_at, TaskRecord.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()

    lease_expiry = current + timedelta(seconds=lease_seconds)
    for task in ready:
        task.status = TaskStatus.EXECUTING.value
        task.attempt_count += 1
        task.lease_generation += 1
        task.lease_owner = worker_id
        task.lease_expires_at = lease_expiry
        task.updated_at = current
        _record_event(
            session,
            "task.claimed",
            f"worker:{worker_id}",
            task,
            {
                "lease_expires_at": lease_expiry.isoformat(),
                "lease_generation": task.lease_generation,
            },
        )
    session.flush()
    return list(ready)


def renew_lease(
    session: Session,
    task_id: UUID,
    worker_id: str,
    *,
    lease_generation: int,
    lease_seconds: int = 60,
    now: datetime | None = None,
) -> TaskRecord:
    _validate_worker(worker_id)
    _validate_lease_generation(lease_generation)
    if not 1 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 1 and 3600")
    current = _now(now)
    task = session.scalar(
        select(TaskRecord)
        .where(
            TaskRecord.id == task_id,
            TaskRecord.status == TaskStatus.EXECUTING.value,
            TaskRecord.lease_owner == worker_id,
            TaskRecord.lease_generation == lease_generation,
            TaskRecord.lease_expires_at > current,
        )
        .with_for_update()
    )
    if task is None:
        raise TaskQueueError(
            "Task lease is missing, expired, or owned by another worker"
        )
    task.lease_expires_at = current + timedelta(seconds=lease_seconds)
    task.updated_at = current
    _record_event(
        session,
        "task.lease_renewed",
        f"worker:{worker_id}",
        task,
        {"lease_expires_at": task.lease_expires_at.isoformat()},
    )
    session.flush()
    return task


def complete_task(
    session: Session,
    task_id: UUID,
    worker_id: str,
    result: dict,
    *,
    lease_generation: int,
    now: datetime | None = None,
) -> TaskRecord:
    _validate_worker(worker_id)
    _validate_lease_generation(lease_generation)
    current = _now(now)
    task = session.scalar(
        select(TaskRecord)
        .where(
            TaskRecord.id == task_id,
            TaskRecord.status == TaskStatus.EXECUTING.value,
            TaskRecord.lease_owner == worker_id,
            TaskRecord.lease_generation == lease_generation,
            TaskRecord.lease_expires_at > current,
        )
        .with_for_update()
    )
    if task is None:
        raise TaskQueueError(
            "Task lease is missing, expired, or owned by another worker"
        )
    if task.cancellation_requested_at is not None:
        raise TaskQueueError(
            "Task cancellation was requested; acknowledge cancellation instead"
        )
    if _deadline_passed(session, task.id, current):
        task.status = TaskStatus.FAILED.value
        task.error_code = "deadline_exceeded"
        task.error_message = "Task deadline elapsed before completion"
    else:
        task.status = TaskStatus.COMPLETED.value
        task.result = result
        task.completed_by = worker_id
        task.error_code = None
        task.error_message = None
    task.lease_owner = None
    task.lease_expires_at = None
    task.updated_at = current
    _record_event(
        session,
        "task.completed"
        if task.status == TaskStatus.COMPLETED.value
        else "task.deadline_exceeded",
        f"worker:{worker_id}",
        task,
    )
    session.flush()
    return task


def acknowledge_task_cancellation(
    session: Session,
    task_id: UUID,
    worker_id: str,
    *,
    lease_generation: int,
    now: datetime | None = None,
) -> TaskRecord:
    """Confirm cooperative cancellation for a currently leased task."""
    _validate_worker(worker_id)
    _validate_lease_generation(lease_generation)
    current = _now(now)
    task = session.scalar(
        select(TaskRecord)
        .where(
            TaskRecord.id == task_id,
            TaskRecord.status == TaskStatus.EXECUTING.value,
            TaskRecord.lease_owner == worker_id,
            TaskRecord.lease_generation == lease_generation,
            TaskRecord.lease_expires_at > current,
            TaskRecord.cancellation_requested_at.is_not(None),
        )
        .with_for_update()
    )
    if task is None:
        raise TaskQueueError(
            "No active cancellation request exists for a task leased by this worker"
        )
    task.status = TaskStatus.CANCELLED.value
    task.lease_owner = None
    task.lease_expires_at = None
    task.updated_at = current
    _record_event(session, "task.cancelled", f"worker:{worker_id}", task)
    session.flush()
    return task


def fail_task(
    session: Session,
    task_id: UUID,
    worker_id: str,
    *,
    lease_generation: int,
    error_code: str,
    error_message: str,
    base_backoff_seconds: int = 5,
    max_backoff_seconds: int = 300,
    retryable: bool = True,
    now: datetime | None = None,
) -> TaskRecord:
    _validate_worker(worker_id)
    _validate_lease_generation(lease_generation)
    if not error_code or len(error_code) > 100:
        raise ValueError("error_code must contain 1-100 characters")
    if not error_message or len(error_message) > 4000:
        raise ValueError("error_message must contain 1-4000 characters")
    if base_backoff_seconds < 1 or max_backoff_seconds < base_backoff_seconds:
        raise ValueError("backoff limits must be positive and maximum must be >= base")
    current = _now(now)
    task = session.scalar(
        select(TaskRecord)
        .where(
            TaskRecord.id == task_id,
            TaskRecord.status == TaskStatus.EXECUTING.value,
            TaskRecord.lease_owner == worker_id,
            TaskRecord.lease_generation == lease_generation,
            TaskRecord.lease_expires_at > current,
        )
        .with_for_update()
    )
    if task is None:
        raise TaskQueueError(
            "Task lease is missing, expired, or owned by another worker"
        )

    if task.cancellation_requested_at is not None:
        task.status = TaskStatus.CANCELLED.value
        task.lease_owner = None
        task.lease_expires_at = None
        task.updated_at = current
        _record_event(session, "task.cancelled", f"worker:{worker_id}", task)
        session.flush()
        return task

    retry_allowed = (
        retryable
        and task.attempt_count < task.max_attempts
        and not _deadline_passed(session, task.id, current)
    )
    task.error_code = error_code
    task.error_message = error_message
    if retry_allowed:
        delay = min(
            base_backoff_seconds * (2 ** max(task.attempt_count - 1, 0)),
            max_backoff_seconds,
        )
        task.status = TaskStatus.ACCEPTED.value
        task.available_at = current + timedelta(seconds=delay)
    else:
        task.status = TaskStatus.FAILED.value
    task.lease_owner = None
    task.lease_expires_at = None
    task.updated_at = current
    _record_event(
        session,
        "task.retry_scheduled" if retry_allowed else "task.failed",
        f"worker:{worker_id}",
        task,
        {
            "error_code": error_code,
            "available_at": task.available_at.isoformat() if retry_allowed else None,
        },
    )
    session.flush()
    return task
