from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from omega_autonomous.models import Base, OutboxEventRecord
from omega_autonomous.outbox_dispatcher import (
    OutboxConsumerRegistry,
    OutboxDispatcher,
    OutboxMessage,
)


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'outbox-runtime.sqlite'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def add_event(session_factory, *, event_type="task.accepted", max_attempts=3):
    with session_factory() as session:
        event = OutboxEventRecord(
            event_key=f"{event_type}:task-123",
            event_type=event_type,
            aggregate_type="task",
            aggregate_id="task-123",
            payload={"task_id": "task-123"},
            available_at=datetime.now(UTC) - timedelta(seconds=1),
            max_attempts=max_attempts,
        )
        session.add(event)
        session.commit()
        return event.id


def dispatcher(session_factory, registry, **kwargs):
    return OutboxDispatcher(
        session_factory,
        dispatcher_id="dispatcher-test",
        registry=registry,
        lease_seconds=30,
        **kwargs,
    )


def test_consumer_success_is_acknowledged_only_after_return(session_factory):
    event_id = add_event(session_factory)
    received = []
    registry = OutboxConsumerRegistry()
    registry.register("task.accepted", received.append)

    result = dispatcher(session_factory, registry).dispatch_once()

    assert result.claimed == 1
    assert result.published == 1
    assert result.retried == result.failed == result.lease_lost == 0
    assert len(received) == 1
    assert isinstance(received[0], OutboxMessage)
    assert received[0].event_key == "task.accepted:task-123"
    assert received[0].lease_generation == 1
    assert received[0].payload["task_id"] == "task-123"
    with pytest.raises(TypeError):
        received[0].payload["task_id"] = "tampered"
    with session_factory() as session:
        event = session.get(OutboxEventRecord, event_id)
        assert event.status == "published"
        assert event.published_at is not None


def test_consumer_failure_is_retried_with_sanitized_error(session_factory):
    event_id = add_event(session_factory)
    registry = OutboxConsumerRegistry()

    def broken(_message):
        raise RuntimeError("credential=do-not-persist")

    registry.register("task.accepted", broken)
    result = dispatcher(session_factory, registry).dispatch_once()

    assert result.retried == 1
    with session_factory() as session:
        event = session.get(OutboxEventRecord, event_id)
        assert event.status == "pending"
        assert event.last_error == "consumer_error:RuntimeError"
        assert "do-not-persist" not in event.last_error


def test_missing_consumer_fails_terminally_without_retry(session_factory):
    event_id = add_event(session_factory)
    result = dispatcher(session_factory, OutboxConsumerRegistry()).dispatch_once()

    assert result.failed == 1
    with session_factory() as session:
        event = session.get(OutboxEventRecord, event_id)
        assert event.status == "failed"
        assert event.last_error == "consumer_not_registered"
        assert event.attempt_count == 1


def test_consumer_registry_rejects_duplicates_and_invalid_types():
    registry = OutboxConsumerRegistry()
    consumer = lambda _message: None
    registry.register("task.accepted", consumer)
    with pytest.raises(ValueError, match="already registered"):
        registry.register("task.accepted", consumer)
    with pytest.raises(ValueError, match="event_type"):
        registry.register("task accepted", consumer)
    with pytest.raises(TypeError, match="callable"):
        registry.register("task.created", None)


def test_dispatcher_validates_runtime_limits(session_factory):
    with pytest.raises(ValueError, match="batch_size"):
        OutboxDispatcher(
            session_factory,
            dispatcher_id="dispatcher",
            registry=OutboxConsumerRegistry(),
            batch_size=0,
        )


def test_dispatcher_instances_use_unique_lease_owners(session_factory):
    registry = OutboxConsumerRegistry()
    first = dispatcher(session_factory, registry)
    second = dispatcher(session_factory, registry)

    assert first.dispatcher_id == second.dispatcher_id
    assert first.lease_owner != second.lease_owner
    assert len(first.lease_owner) <= 200
    assert len(second.lease_owner) <= 200
