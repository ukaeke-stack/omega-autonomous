from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol


class TaskStatus(StrEnum):
    ACCEPTED = "accepted"
    EXECUTING = "executing"
    COMPLETED = "completed"
    VERIFIED = "verified"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskStateError(ValueError):
    """Raised when a task state transition violates the lifecycle rules."""


class MutableTask(Protocol):
    status: str
    attempt_count: int
    max_attempts: int
    updated_at: datetime


_ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.ACCEPTED: frozenset({TaskStatus.EXECUTING, TaskStatus.CANCELLED}),
    TaskStatus.EXECUTING: frozenset(
        {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
    TaskStatus.COMPLETED: frozenset({TaskStatus.VERIFIED, TaskStatus.FAILED}),
    TaskStatus.VERIFIED: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.ACCEPTED}),
    TaskStatus.CANCELLED: frozenset(),
}


def transition_task(
    task: MutableTask,
    target: TaskStatus,
    *,
    now: datetime | None = None,
) -> None:
    """Validate and apply one task lifecycle transition.

    Attempt count increments only when execution actually starts. Failed tasks may
    return to accepted only while a retry remains; terminal states cannot be reopened.
    """
    try:
        current = TaskStatus(task.status)
    except ValueError as exc:
        raise TaskStateError(f"Unknown current task status: {task.status}") from exc

    if target not in _ALLOWED_TRANSITIONS[current]:
        raise TaskStateError(f"Task cannot transition from {current.value} to {target.value}")

    if (
        target is TaskStatus.ACCEPTED
        and current is TaskStatus.FAILED
        and task.attempt_count >= task.max_attempts
    ):
        raise TaskStateError("Task has exhausted its maximum execution attempts")

    if target is TaskStatus.EXECUTING:
        if task.attempt_count >= task.max_attempts:
            raise TaskStateError("Task has exhausted its maximum execution attempts")
        task.attempt_count += 1

    task.status = target.value
    task.updated_at = now or datetime.now(UTC)
