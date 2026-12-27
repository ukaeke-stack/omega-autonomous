import time
from datetime import UTC, datetime, timedelta
from threading import Thread

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from omega_autonomous.models import AuditEventRecord, Base, TaskRecord
from omega_autonomous.worker import (
    TaskCancelled,
    TaskContext,
    TaskHandlerRegistry,
    WorkerRuntime,
)


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'worker-tests.sqlite'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def add_task(
    session_factory,
    task_type: str = "test.echo",
    *,
    deadline_at: datetime | None = None,
) -> TaskRecord:
    with session_factory() as session:
        task = TaskRecord(
            task_type=task_type,
            status="accepted",
            payload={"message": "worker result"},
            created_by="worker-test",
            max_attempts=3,
            available_at=datetime.now(UTC) - timedelta(seconds=2),
            deadline_at=deadline_at,
        )
        session.add(task)
        session.commit()
        session.refresh(task)
        return task


def runtime(session_factory, registry: TaskHandlerRegistry) -> WorkerRuntime:
    return WorkerRuntime(
        session_factory,
        worker_id="worker-unit",
        registry=registry,
        concurrency=1,
        lease_seconds=3,
        heartbeat_interval_seconds=0.05,
    )


def test_worker_executes_registered_handler_and_persists_result(session_factory) -> None:
    task = add_task(session_factory)
    registry = TaskHandlerRegistry()
    registry.register(
        "test.echo",
        lambda context: {"summary": context.payload["message"], "source": "test-handler"},
    )

    assert runtime(session_factory, registry).run_once() == 1

    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "completed"
        assert persisted.completed_by == "worker-unit"
        assert persisted.result == {
            "summary": "worker result",
            "source": "test-handler",
        }
        event_types = session.scalars(
            select(AuditEventRecord.event_type).where(
                AuditEventRecord.resource_id == str(task.id)
            )
        ).all()
        assert "task.claimed" in event_types
        assert "task.completed" in event_types


def test_worker_fails_unregistered_task_type_without_retry(session_factory) -> None:
    task = add_task(session_factory, task_type="missing.handler")

    assert runtime(session_factory, TaskHandlerRegistry()).run_once() == 1

    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "failed"
        assert persisted.error_code == "handler_not_registered"
        assert persisted.attempt_count == 1


def test_worker_retries_handler_errors_without_persisting_exception_secrets(
    session_factory,
) -> None:
    task = add_task(session_factory)
    registry = TaskHandlerRegistry()

    def broken_handler(_context: TaskContext) -> dict:
        raise RuntimeError("sensitive token should not enter task records")

    registry.register("test.echo", broken_handler)
    runtime(session_factory, registry).run_once()

    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "accepted"
        assert persisted.error_code == "handler_error"
        assert persisted.error_message == "Task handler raised RuntimeError"
        assert "sensitive token" not in (persisted.error_message or "")


def test_worker_renews_lease_during_long_handler(session_factory) -> None:
    task = add_task(session_factory)
    registry = TaskHandlerRegistry()
    registry.register(
        "test.echo",
        lambda _context: (time.sleep(0.2) or {"summary": "long task finished"}),
    )

    runtime(session_factory, registry).run_once()

    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "completed"
        event_types = session.scalars(
            select(AuditEventRecord.event_type).where(
                AuditEventRecord.resource_id == str(task.id)
            )
        ).all()
        assert "task.lease_renewed" in event_types


def test_worker_observes_and_acknowledges_cooperative_cancellation(session_factory) -> None:
    task = add_task(session_factory)
    registry = TaskHandlerRegistry()

    def cancel_handler(context: TaskContext) -> dict:
        def request_cancellation() -> None:
            with session_factory() as session:
                persisted = session.get(TaskRecord, task.id)
                assert persisted is not None
                persisted.cancellation_requested_at = datetime.now(UTC)
                session.commit()

        cancellation_thread = Thread(target=request_cancellation)
        cancellation_thread.start()
        deadline = time.monotonic() + 2
        while not context.cancellation_requested and time.monotonic() < deadline:
            time.sleep(0.01)
        cancellation_thread.join(timeout=1)
        context.raise_if_cancelled()
        return {"summary": "should not complete"}

    registry.register("test.echo", cancel_handler)
    runtime(session_factory, registry).run_once()

    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "cancelled"
        assert persisted.lease_owner is None


def test_handler_registry_rejects_duplicate_or_invalid_task_types() -> None:
    registry = TaskHandlerRegistry()
    handler = lambda _context: {"summary": "ok"}
    registry.register("test.echo", handler)

    with pytest.raises(ValueError, match="already registered"):
        registry.register("test.echo", handler)
    with pytest.raises(ValueError, match="task_type"):
        registry.register("Test Echo", handler)


def test_worker_does_not_treat_handler_requested_cancel_as_success(session_factory) -> None:
    task = add_task(session_factory)
    registry = TaskHandlerRegistry()

    def cancelled_handler(_context: TaskContext) -> dict:
        raise TaskCancelled("handler stopped")

    registry.register("test.echo", cancelled_handler)
    runtime(session_factory, registry).run_once()

    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "failed"
        assert persisted.error_code == "handler_cancelled"



def test_worker_propagates_deadline_and_stops_cooperative_handler(session_factory) -> None:
    task = add_task(
        session_factory,
        deadline_at=datetime.now(UTC) + timedelta(seconds=0.2),
    )
    registry = TaskHandlerRegistry()

    def deadline_aware_handler(context: TaskContext) -> dict:
        while True:
            context.raise_if_cancelled()
            time.sleep(0.01)

    registry.register("test.echo", deadline_aware_handler)
    runtime(session_factory, registry).run_once()

    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "failed"
        assert persisted.error_code == "task_deadline_exceeded"
        assert persisted.lease_owner is None
