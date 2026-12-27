from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from omega_autonomous.models import AuditEventRecord, Base, TaskRecord
from omega_autonomous.task_queue import (
    TaskQueueError,
    acknowledge_task_cancellation,
    claim_tasks,
    complete_task,
    fail_task,
    renew_lease,
)


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def add_task(session: Session, **overrides) -> TaskRecord:
    values = {
        "task_type": "research",
        "payload": {"query": "test"},
        "created_by": "test-operator",
        "max_attempts": 3,
        "available_at": datetime(2026, 12, 27, 11, tzinfo=UTC),
    }
    values.update(overrides)
    task = TaskRecord(**values)
    session.add(task)
    session.flush()
    return task


def test_claim_assigns_lease_and_increments_attempt(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)

    claimed = claim_tasks(session, "worker-a", now=now, lease_seconds=90)

    assert [item.id for item in claimed] == [task.id]
    assert task.status == "executing"
    assert task.attempt_count == 1
    assert task.lease_owner == "worker-a"
    assert task.lease_expires_at == now + timedelta(seconds=90)


def test_lease_can_only_be_renewed_by_current_owner(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now)

    renewed = renew_lease(
        session, task.id, "worker-a", lease_generation=task.lease_generation, now=now + timedelta(seconds=10), lease_seconds=120
    )
    assert renewed.lease_expires_at == now + timedelta(seconds=130)

    with pytest.raises(TaskQueueError, match="owned by another worker"):
        renew_lease(session, task.id, "worker-b", lease_generation=task.lease_generation, now=now + timedelta(seconds=11))


def test_completion_releases_lease_and_sets_completed_not_verified(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now)

    completed = complete_task(
        session, task.id, "worker-a", {"summary": "done"}, lease_generation=task.lease_generation, now=now + timedelta(seconds=5)
    )

    assert completed.status == "completed"
    assert completed.completed_by == "worker-a"
    assert completed.result == {"summary": "done"}
    assert completed.lease_owner is None
    assert completed.lease_expires_at is None


def test_expired_lease_is_recovered_and_reclaimed(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now, lease_seconds=10)

    reclaimed = claim_tasks(
        session, "worker-b", now=now + timedelta(seconds=11), lease_seconds=30
    )

    assert [item.id for item in reclaimed] == [task.id]
    assert task.status == "executing"
    assert task.attempt_count == 2
    assert task.lease_owner == "worker-b"
    assert task.error_code == "worker_lease_expired"


def test_failure_uses_bounded_exponential_backoff(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now)

    failed = fail_task(
        session,
        task.id,
        "worker-a",
        lease_generation=task.lease_generation,
        error_code="provider_timeout",
        error_message="Provider did not respond",
        base_backoff_seconds=7,
        max_backoff_seconds=20,
        now=now + timedelta(seconds=2),
    )

    assert failed.status == "accepted"
    assert failed.available_at == now + timedelta(seconds=9)
    assert failed.lease_owner is None
    assert claim_tasks(session, "worker-b", now=now + timedelta(seconds=8)) == []
    assert len(claim_tasks(session, "worker-b", now=now + timedelta(seconds=9))) == 1


def test_exhausted_attempts_become_terminal_failed(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session, max_attempts=1)
    claim_tasks(session, "worker-a", now=now)

    failed = fail_task(
        session,
        task.id,
        "worker-a",
        lease_generation=task.lease_generation,
        error_code="fatal",
        error_message="No retry possible",
        now=now + timedelta(seconds=1),
    )

    assert failed.status == "failed"
    assert claim_tasks(session, "worker-b", now=now + timedelta(days=1)) == []


def test_expired_deadline_prevents_claim(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session, deadline_at=now - timedelta(seconds=1))

    assert claim_tasks(session, "worker-a", now=now) == []
    assert task.status == "failed"
    assert task.error_code == "deadline_exceeded"


def test_worker_cannot_complete_after_lease_expiry(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now, lease_seconds=5)

    with pytest.raises(TaskQueueError, match="missing, expired"):
        complete_task(
            session, task.id, "worker-a", {"summary": "late"}, lease_generation=task.lease_generation, now=now + timedelta(seconds=6)
        )



def test_task_transitions_are_audited_in_the_same_transaction(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now)
    complete_task(session, task.id, "worker-a", {"summary": "done"}, lease_generation=task.lease_generation, now=now)

    events = session.scalars(
        select(AuditEventRecord)
        .where(AuditEventRecord.resource_id == str(task.id))
        .order_by(AuditEventRecord.created_at, AuditEventRecord.event_type)
    ).all()

    assert {event.event_type for event in events} == {"task.claimed", "task.completed"}
    assert {event.actor for event in events} == {"worker:worker-a"}



def test_worker_acknowledges_cooperative_cancellation(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now)
    task.cancellation_requested_at = now + timedelta(seconds=1)

    with pytest.raises(TaskQueueError, match="cancellation was requested"):
        complete_task(
            session, task.id, "worker-a", {"summary": "must not complete"},
            lease_generation=task.lease_generation,
            now=now + timedelta(seconds=2),
        )

    cancelled = acknowledge_task_cancellation(
        session, task.id, "worker-a", lease_generation=task.lease_generation, now=now + timedelta(seconds=3)
    )
    assert cancelled.status == "cancelled"
    assert cancelled.lease_owner is None
    assert cancelled.lease_expires_at is None



def test_expired_lease_does_not_retry_a_cancelled_task(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now, lease_seconds=5)
    task.cancellation_requested_at = now + timedelta(seconds=1)

    assert claim_tasks(session, "worker-b", now=now + timedelta(seconds=6)) == []
    assert task.status == "cancelled"
    assert task.lease_owner is None
    assert task.lease_expires_at is None



def test_non_retryable_failure_is_terminal_before_attempt_limit(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session, max_attempts=5)
    claim_tasks(session, "worker-a", now=now)

    failed = fail_task(
        session,
        task.id,
        "worker-a",
        lease_generation=task.lease_generation,
        error_code="handler_not_registered",
        error_message="No approved handler is registered",
        retryable=False,
        now=now + timedelta(seconds=1),
    )

    assert failed.status == "failed"
    assert failed.attempt_count == 1
    assert claim_tasks(session, "worker-b", now=now + timedelta(days=1)) == []


def test_stale_lease_generation_cannot_mutate_reclaimed_task(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_task(session)
    claim_tasks(session, "worker-a", now=now, lease_seconds=5)
    stale_generation = task.lease_generation
    reclaimed = claim_tasks(session, "worker-a", now=now + timedelta(seconds=6), lease_seconds=30)
    assert [item.id for item in reclaimed] == [task.id]
    assert task.lease_generation == stale_generation + 1
    with pytest.raises(TaskQueueError, match="missing, expired"):
        renew_lease(session, task.id, "worker-a", lease_generation=stale_generation, now=now + timedelta(seconds=7))
    with pytest.raises(TaskQueueError, match="missing, expired"):
        complete_task(session, task.id, "worker-a", {"summary": "stale"}, lease_generation=stale_generation, now=now + timedelta(seconds=7))
    completed = complete_task(session, task.id, "worker-a", {"summary": "current"}, lease_generation=task.lease_generation, now=now + timedelta(seconds=7))
    assert completed.status == "completed"
    assert completed.result == {"summary": "current"}
