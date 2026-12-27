from datetime import UTC, datetime, timedelta
from time import sleep

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from omega_autonomous.dispatcher import OutboxDispatcher, OutboxMessage
from omega_autonomous.models import Base, OutboxEventRecord
from omega_autonomous.outbox import claim_outbox_events


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'dispatcher-tests.sqlite'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def add_event(session_factory) -> OutboxEventRecord:
    with session_factory() as session:
        event = OutboxEventRecord(
            event_key="task.accepted:task-123",
            event_type="task.accepted",
            aggregate_type="task",
            aggregate_id="task-123",
            payload={"task_id": "task-123", "nested": {"value": "original"}},
            available_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        session.add(event)
        session.commit()
        session.refresh(event)
        return event


class RecordingPublisher:
    def __init__(self):
        self.messages: list[OutboxMessage] = []

    def publish(self, message: OutboxMessage) -> None:
        self.messages.append(message)


def test_dispatcher_publishes_snapshot_and_acknowledges(session_factory) -> None:
    event = add_event(session_factory)
    publisher = RecordingPublisher()
    dispatcher = OutboxDispatcher(
        session_factory,
        dispatcher_id="dispatcher-a",
        publisher=publisher,
    )

    assert dispatcher.run_once() == 1

    assert len(publisher.messages) == 1
    message = publisher.messages[0]
    assert message.id == event.id
    assert message.event_key == event.event_key
    assert message.event_type == "task.accepted"
    assert message.lease_generation == 1
    assert message.payload == {"task_id": "task-123", "nested": {"value": "original"}}
    message.payload["nested"]["value"] = "mutated"
    with session_factory() as session:
        persisted = session.get(OutboxEventRecord, event.id)
        assert persisted is not None
        assert persisted.status == "published"
        assert persisted.published_at is not None
        assert persisted.lease_owner is None
        assert persisted.payload["nested"]["value"] == "original"


def test_dispatcher_sanitizes_publisher_failures_and_retries(session_factory) -> None:
    event = add_event(session_factory)

    class BrokenPublisher:
        def publish(self, _message: OutboxMessage) -> None:
            raise RuntimeError("provider response contained a sensitive credential")

    dispatcher = OutboxDispatcher(
        session_factory,
        dispatcher_id="dispatcher-a",
        publisher=BrokenPublisher(),
        base_backoff_seconds=7,
        max_backoff_seconds=20,
    )

    started_at = datetime.now(UTC)
    assert dispatcher.run_once() == 1

    with session_factory() as session:
        persisted = session.get(OutboxEventRecord, event.id)
        assert persisted is not None
        assert persisted.status == "pending"
        assert persisted.last_error == "Publisher raised RuntimeError"
        assert "sensitive credential" not in (persisted.last_error or "")
        assert persisted.lease_owner is None
        retry_at = persisted.available_at
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        assert started_at + timedelta(seconds=6) <= retry_at
        assert retry_at <= started_at + timedelta(seconds=8)


def test_dispatcher_renews_lease_during_long_publish(session_factory) -> None:
    event = add_event(session_factory)

    class SlowPublisher:
        def publish(self, _message: OutboxMessage) -> None:
            sleep(1.2)

    dispatcher = OutboxDispatcher(
        session_factory,
        dispatcher_id="dispatcher-a",
        publisher=SlowPublisher(),
        lease_seconds=1,
    )
    assert dispatcher.run_once() == 1

    with session_factory() as session:
        persisted = session.get(OutboxEventRecord, event.id)
        assert persisted is not None
        assert persisted.status == "published"
        assert persisted.lease_generation == 1


def test_stale_dispatcher_generation_cannot_ack_after_reclaim(session_factory) -> None:
    event = add_event(session_factory)

    class ReclaimingPublisher:
        def publish(self, _message: OutboxMessage) -> None:
            with session_factory() as session:
                current = session.get(OutboxEventRecord, event.id)
                assert current is not None
                current.status = "pending"
                current.lease_owner = None
                current.lease_expires_at = None
                session.commit()
                claimed = claim_outbox_events(session, "dispatcher-a")
                assert len(claimed) == 1
                session.commit()

    dispatcher = OutboxDispatcher(
        session_factory,
        dispatcher_id="dispatcher-a",
        publisher=ReclaimingPublisher(),
    )
    assert dispatcher.run_once() == 1

    with session_factory() as session:
        persisted = session.get(OutboxEventRecord, event.id)
        assert persisted is not None
        assert persisted.status == "leased"
        assert persisted.lease_generation == 2


def test_dispatcher_rejects_invalid_runtime_limits(session_factory) -> None:
    publisher = RecordingPublisher()
    with pytest.raises(ValueError, match="batch_size"):
        OutboxDispatcher(
            session_factory,
            dispatcher_id="dispatcher-a",
            publisher=publisher,
            batch_size=0,
        )
    with pytest.raises(ValueError, match="lease_seconds"):
        OutboxDispatcher(
            session_factory,
            dispatcher_id="dispatcher-a",
            publisher=publisher,
            lease_seconds=0,
    )
    with pytest.raises(ValueError, match="poll_interval_seconds"):
        OutboxDispatcher(
            session_factory,
            dispatcher_id="dispatcher-a",
            publisher=publisher,
            poll_interval_seconds=0,
        )
