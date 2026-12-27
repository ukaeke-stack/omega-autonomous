from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from omega_autonomous.action_ledger import (
    ActionLedgerError,
    begin_action,
    complete_action,
    fail_action,
    payload_digest,
    prepare_action,
    recover_uncertain_actions,
)
from omega_autonomous.models import Base, TaskRecord


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def leased_task(session: Session, now: datetime) -> TaskRecord:
    task = TaskRecord(
        task_type="test",
        payload={"job": "send"},
        created_by="test",
        status="executing",
        attempt_count=1,
        max_attempts=3,
        lease_owner="worker-a",
        lease_generation=3,
        lease_expires_at=now + timedelta(minutes=1),
    )
    session.add(task)
    session.flush()
    return task


def test_payload_digest_is_order_independent_and_rejects_non_json():
    assert payload_digest({"a": 1, "b": 2}) == payload_digest({"b": 2, "a": 1})
    with pytest.raises(ValueError, match="JSON-serializable"):
        payload_digest({"not_json": object()})


def test_prepare_action_is_idempotent_and_rejects_key_payload_reuse(session: Session):
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = leased_task(session, now)
    first = prepare_action(
        session, task.id, "send-report", "mail-provider", {"to": "ops@example.test"},
        provider_idempotency_key="task-action-1",
    )
    repeated = prepare_action(
        session, task.id, "send-report", "mail-provider", {"to": "ops@example.test"},
        provider_idempotency_key="task-action-1",
    )
    assert repeated.id == first.id
    assert first.payload == {"to": "ops@example.test"}
    with pytest.raises(ActionLedgerError, match="different provider or payload"):
        prepare_action(session, task.id, "send-report", "mail-provider", {"to": "other@example.test"},
                       provider_idempotency_key="task-action-1")


def test_action_lifecycle_requires_current_task_lease(session: Session):
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = leased_task(session, now)
    action = prepare_action(session, task.id, "publish", "social-api", {"text": "hello"})
    begun = begin_action(session, action.id, "worker-a", 3, now=now)
    assert begun.status == "executing"
    completed = complete_action(
        session, action.id, "worker-a", 3, {"provider_id": "remote-123"}, now=now
    )
    assert completed.status == "completed"
    assert completed.outcome == {"provider_id": "remote-123"}
    with pytest.raises(ActionLedgerError, match="Only a prepared action"):
        begin_action(session, action.id, "worker-a", 3, now=now)



def test_definitive_provider_failure_is_recorded_and_not_replayed(session: Session):
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = leased_task(session, now)
    action = prepare_action(session, task.id, "send", "mail-provider", {"to": "ops@example.test"})
    begin_action(session, action.id, "worker-a", 3, now=now)

    failed = fail_action(
        session, action.id, "worker-a", 3, "provider_rejected", now=now
    )

    assert failed.status == "failed"
    assert failed.error_code == "provider_rejected"
    assert failed.lease_owner is None
    with pytest.raises(ActionLedgerError, match="Only a prepared action"):
        begin_action(session, action.id, "worker-a", 3, now=now)


def test_stale_worker_cannot_begin_action(session: Session):
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = leased_task(session, now)
    action = prepare_action(session, task.id, "publish", "social-api", {"text": "hello"})
    with pytest.raises(ActionLedgerError, match="lease is missing"):
        begin_action(session, action.id, "worker-a", 2, now=now)
    assert action.status == "prepared"


def test_lost_task_lease_moves_executing_action_to_unknown_not_retry(session: Session):
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = leased_task(session, now)
    action = prepare_action(session, task.id, "send", "mail-provider", {"to": "ops@example.test"})
    begin_action(session, action.id, "worker-a", 3, now=now)
    task.status = "accepted"
    task.lease_owner = None
    task.lease_expires_at = None
    recovered = recover_uncertain_actions(session, now=now + timedelta(seconds=1))
    assert [item.id for item in recovered] == [action.id]
    assert action.status == "unknown"
    assert action.error_code == "remote_outcome_unknown"
    assert action.lease_owner is None
    assert recover_uncertain_actions(session, now=now + timedelta(seconds=2)) == []
