from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from omega_autonomous.models import AuditEventRecord, Base, OutboxEventRecord
from omega_autonomous.outbox import (
    OutboxError,
    claim_outbox_events,
    fail_outbox_event,
    mark_outbox_published,
    renew_outbox_lease,
)


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def add_event(session: Session, **overrides) -> OutboxEventRecord:
    values = {
        "event_key": "task.accepted:task-123",
        "event_type": "task.accepted",
        "aggregate_type": "task",
        "aggregate_id": "task-123",
        "payload": {"task_id": "task-123"},
        "available_at": datetime(2026, 12, 27, 11, tzinfo=UTC),
        "max_attempts": 3,
    }
    values.update(overrides)
    event = OutboxEventRecord(**values)
    session.add(event)
    session.flush()
    return event


def test_claim_leases_event_and_increments_delivery_attempt(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session)

    claimed = claim_outbox_events(session, "dispatcher-a", now=now, lease_seconds=90)

    assert [item.id for item in claimed] == [event.id]
    assert event.status == "leased"
    assert event.attempt_count == 1
    assert event.lease_generation == 1
    assert event.lease_owner == "dispatcher-a"
    assert event.lease_expires_at == now + timedelta(seconds=90)


def test_only_current_dispatcher_can_acknowledge(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session)
    claim_outbox_events(session, "dispatcher-a", now=now)

    with pytest.raises(OutboxError, match="owned by another dispatcher"):
        mark_outbox_published(
            session, event.id, "dispatcher-b", lease_generation=1, now=now + timedelta(seconds=1)
        )

    published = mark_outbox_published(
        session, event.id, "dispatcher-a", lease_generation=1, now=now + timedelta(seconds=1)
    )
    assert published.status == "published"
    assert published.published_at == now + timedelta(seconds=1)
    assert published.lease_owner is None


def test_delivery_failure_uses_bounded_exponential_backoff(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session)
    claim_outbox_events(session, "dispatcher-a", now=now)

    failed = fail_outbox_event(
        session,
        event.id,
        "dispatcher-a",
        lease_generation=1,
        error="broker unavailable",
        base_backoff_seconds=7,
        max_backoff_seconds=20,
        now=now + timedelta(seconds=2),
    )
    assert failed.status == "pending"
    assert failed.available_at == now + timedelta(seconds=9)
    assert failed.lease_owner is None
    assert claim_outbox_events(session, "dispatcher-b", now=now + timedelta(seconds=8)) == []
    assert len(claim_outbox_events(session, "dispatcher-b", now=now + timedelta(seconds=9))) == 1


def test_expired_delivery_lease_is_recovered(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session)
    claim_outbox_events(session, "dispatcher-a", now=now, lease_seconds=5)

    reclaimed = claim_outbox_events(session, "dispatcher-b", now=now + timedelta(seconds=6))
    assert [item.id for item in reclaimed] == [event.id]
    assert event.status == "leased"
    assert event.attempt_count == 2
    assert event.lease_owner == "dispatcher-b"
    assert event.last_error == "Dispatcher lease expired; event returned to outbox"


def test_exhausted_delivery_attempts_become_terminal_failed(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session, max_attempts=1)
    claim_outbox_events(session, "dispatcher-a", now=now)

    failed = fail_outbox_event(
        session, event.id, "dispatcher-a", lease_generation=1, error="permanent failure", now=now
    )
    assert failed.status == "failed"
    assert claim_outbox_events(session, "dispatcher-b", now=now + timedelta(days=1)) == []


def test_outbox_lifecycle_is_audited(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session)
    claim_outbox_events(session, "dispatcher-a", now=now)
    mark_outbox_published(
        session, event.id, "dispatcher-a", lease_generation=1, now=now + timedelta(seconds=1)
    )

    events = session.scalars(
        select(AuditEventRecord).where(AuditEventRecord.resource_id == str(event.id))
    ).all()
    assert {item.event_type for item in events} == {"outbox.claimed", "outbox.published"}


def test_dispatcher_can_renew_its_own_active_lease(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session)
    claim_outbox_events(session, "dispatcher-a", now=now, lease_seconds=10)

    renewed = renew_outbox_lease(
        session,
        event.id,
        "dispatcher-a",
        lease_generation=1,
        now=now + timedelta(seconds=5),
        lease_seconds=90,
    )
    assert renewed.lease_expires_at == now + timedelta(seconds=95)

    with pytest.raises(OutboxError, match="owned by another dispatcher"):
        renew_outbox_lease(
            session, event.id, "dispatcher-b", lease_generation=1, now=now + timedelta(seconds=6)
        )


def test_reclaimed_event_rejects_stale_generation_for_same_dispatcher(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session)
    claim_outbox_events(session, "dispatcher-a", now=now, lease_seconds=5)

    reclaimed = claim_outbox_events(session, "dispatcher-a", now=now + timedelta(seconds=6))
    assert len(reclaimed) == 1
    assert event.lease_generation == 2

    with pytest.raises(OutboxError, match="missing, expired, or owned"):
        renew_outbox_lease(
            session,
            event.id,
            "dispatcher-a",
            lease_generation=1,
            now=now + timedelta(seconds=7),
        )
    with pytest.raises(OutboxError, match="missing, expired, or owned"):
        mark_outbox_published(
            session,
            event.id,
            "dispatcher-a",
            lease_generation=1,
            now=now + timedelta(seconds=7),
        )
    with pytest.raises(OutboxError, match="missing, expired, or owned"):
        fail_outbox_event(
            session,
            event.id,
            "dispatcher-a",
            lease_generation=1,
            error="stale failure",
            now=now + timedelta(seconds=7),
        )

    published = mark_outbox_published(
        session,
        event.id,
        "dispatcher-a",
        lease_generation=2,
        now=now + timedelta(seconds=7),
    )
    assert published.status == "published"


def test_lease_generation_must_be_a_positive_non_boolean_integer(session: Session) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    event = add_event(session)
    claim_outbox_events(session, "dispatcher-a", now=now)

    for invalid in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="lease_generation"):
            mark_outbox_published(
                session,
                event.id,
                "dispatcher-a",
                lease_generation=invalid,
                now=now + timedelta(seconds=1),
            )
