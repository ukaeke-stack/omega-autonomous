from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from omega_autonomous.task_state import TaskStateError, TaskStatus, transition_task


def make_task(status: str = "accepted", attempts: int = 0, maximum: int = 3):
    return SimpleNamespace(
        status=status,
        attempt_count=attempts,
        max_attempts=maximum,
        updated_at=None,
    )


def test_starting_execution_increments_attempt_count() -> None:
    task = make_task()
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)

    transition_task(task, TaskStatus.EXECUTING, now=timestamp)

    assert task.status == "executing"
    assert task.attempt_count == 1
    assert task.updated_at == timestamp


def test_failed_task_can_be_requeued_when_attempts_remain() -> None:
    task = make_task(status="failed", attempts=1)

    transition_task(task, TaskStatus.ACCEPTED)

    assert task.status == "accepted"
    assert task.attempt_count == 1


def test_failed_task_cannot_be_requeued_after_maximum_attempts() -> None:
    task = make_task(status="failed", attempts=3, maximum=3)

    with pytest.raises(TaskStateError, match="exhausted"):
        transition_task(task, TaskStatus.ACCEPTED)


def test_execution_cannot_start_after_maximum_attempts() -> None:
    task = make_task(attempts=3, maximum=3)

    with pytest.raises(TaskStateError, match="exhausted"):
        transition_task(task, TaskStatus.EXECUTING)


@pytest.mark.parametrize("status", ["verified", "cancelled"])
def test_terminal_states_cannot_be_reopened(status: str) -> None:
    task = make_task(status=status)

    with pytest.raises(TaskStateError, match="cannot transition"):
        transition_task(task, TaskStatus.ACCEPTED)


def test_completed_task_requires_verification_or_rejection() -> None:
    task = make_task(status="completed")

    with pytest.raises(TaskStateError, match="cannot transition"):
        transition_task(task, TaskStatus.EXECUTING)

    transition_task(task, TaskStatus.VERIFIED)
    assert task.status == "verified"


def test_unknown_state_is_rejected() -> None:
    task = make_task(status="success")

    with pytest.raises(TaskStateError, match="Unknown current"):
        transition_task(task, TaskStatus.VERIFIED)
