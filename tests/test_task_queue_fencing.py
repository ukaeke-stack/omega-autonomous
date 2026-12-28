from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from omega_autonomous.models import Base, TaskRecord
from omega_autonomous.task_queue import (
    TaskQueueError,
    acknowledge_task_cancellation,
    claim_tasks,
    fail_task,
)


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def add_task(session: Session) -> TaskRecord:
    task = TaskRecord(
        task_type="research",
        payload={"query": "fencing"},
        created_by="test-operator",
        max_attempts=3,
        available_at=datetime(2026, 12, 27, 11, tzinfo=UTC),
    )
    session.add(task)
    session.flush()
    return task


def reclaim_same_worker(session: Session, task: TaskRecord) -> tuple[datetime, int]:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    claim_tasks(session, "worker-a", now=now, lease_seconds=5)
    stale_generation = task.lease_generation
    reclaimed = claim_tasks(
        session,
        "worker-a",
        now=now + timedelta(seconds=6),
        lease_seconds=30,
    )
    assert [item.id for item in reclaimed] == [task.id]
    assert task.lease_generation == stale_generation + 1
    return now, stale_generation


def test_stale_generation_cannot_record_failure_after_reclaim(session: Session) -> None:
    task = add_task(session)
    now, stale_generation = reclaim_same_worker(session, task)

    with pytest.raises(TaskQueueError, match="missing, expired"):
        fail_task(
            session,
            task.id,
            "worker-a",
            lease_generation=stale_generation,
            error_code="stale_failure",
            error_message="Must not overwrite the current attempt",
            now=now + timedelta(seconds=7),
        )

    assert task.status == "executing"
    assert task.error_code == "worker_lease_expired"
    assert task.lease_generation == stale_generation + 1


def test_stale_generation_cannot_acknowledge_current_cancellation(session: Session) -> None:
    task = add_task(session)
    now, stale_generation = reclaim_same_worker(session, task)
    task.cancellation_requested_at = now + timedelta(seconds=7)

    with pytest.raises(TaskQueueError, match="No active cancellation request"):
        acknowledge_task_cancellation(
            session,
            task.id,
            "worker-a",
            lease_generation=stale_generation,
            now=now + timedelta(seconds=8),
        )

    assert task.status == "executing"
    assert task.lease_owner == "worker-a"
    assert task.lease_generation == stale_generation + 1
