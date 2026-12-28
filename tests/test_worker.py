import time
from datetime import UTC, datetime, timedelta
from threading import Thread

import pytest
from omega_autonomous.models import AuditEventRecord, Base, TaskRecord
from omega_autonomous.worker import (
    TaskCancelled,
    TaskContext,
    TaskHandlerRegistry,
    WorkerRuntime,
)
from omega_autonomous.worker_identity import (
    WorkerAuthenticationError,
    register_worker_identity,
    revoke_worker_identity,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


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
    with session_factory() as session:
        _, token = register_worker_identity(
            session,
            worker_id="worker-unit",
            allowed_task_types=["test.echo", "missing.handler", "other.task"],
            max_concurrency=2,
            actor_id="test-operator",
        )
        session.commit()
    return WorkerRuntime(
        session_factory,
        worker_id="worker-unit",
        worker_token=token,
        registry=registry,
        concurrency=1,
        lease_seconds=3,
        heartbeat_interval_seconds=0.05,
    )


def test_worker_executes_registered_handler_and_persists_result(
    session_factory,
) -> None:
    task = add_task(session_factory)
    registry = TaskHandlerRegistry()
    registry.register(
        "test.echo",
        lambda context: {
            "summary": context.payload["message"],
            "source": "test-handler",
        },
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
        lambda _context: time.sleep(0.2) or {"summary": "long task finished"},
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


def test_worker_observes_and_acknowledges_cooperative_cancellation(
    session_factory,
) -> None:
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


def test_worker_does_not_treat_handler_requested_cancel_as_success(
    session_factory,
) -> None:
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


def test_worker_propagates_deadline_and_stops_cooperative_handler(
    session_factory,
) -> None:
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


def test_worker_identity_rejects_invalid_token_before_claim(session_factory) -> None:
    task = add_task(session_factory)
    runtime_instance = runtime(session_factory, TaskHandlerRegistry())
    runtime_instance.worker_token = "invalid-token"
    with pytest.raises(WorkerAuthenticationError):
        runtime_instance.run_once()
    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "accepted"


def test_worker_identity_task_scope_prevents_unauthorized_claim(
    session_factory,
) -> None:
    task = add_task(session_factory, task_type="other.task")
    with session_factory() as session:
        _, token = register_worker_identity(
            session,
            worker_id="research-only",
            allowed_task_types=["test.echo"],
            max_concurrency=1,
            actor_id="test-operator",
        )
        session.commit()
    worker = WorkerRuntime(
        session_factory,
        worker_id="research-only",
        worker_token=token,
        concurrency=1,
        lease_seconds=3,
        heartbeat_interval_seconds=0.05,
    )
    assert worker.run_once() == 0
    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None and persisted.status == "accepted"


def test_revoked_worker_cannot_claim_tasks(session_factory) -> None:
    task = add_task(session_factory)
    worker = runtime(session_factory, TaskHandlerRegistry())
    with session_factory() as session:
        revoke_worker_identity(session, "worker-unit", actor_id="test-operator")
        session.commit()
    with pytest.raises(WorkerAuthenticationError):
        worker.run_once()
    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None and persisted.status == "accepted"


def test_worker_concurrency_cannot_exceed_registered_limit(session_factory) -> None:
    worker = runtime(session_factory, TaskHandlerRegistry())
    worker.concurrency = 3
    with pytest.raises(WorkerAuthenticationError, match="concurrency"):
        worker.run_once()


def test_revocation_during_execution_prevents_worker_completion(
    session_factory,
) -> None:
    task = add_task(session_factory)
    registry = TaskHandlerRegistry()

    def revoke_during_handler(context: TaskContext) -> dict:
        with session_factory() as session:
            revoke_worker_identity(session, "worker-unit", actor_id="test-operator")
            session.commit()
        deadline = time.monotonic() + 1
        while not context.cancellation_requested and time.monotonic() < deadline:
            time.sleep(0.01)
        context.raise_if_cancelled()
        return {"summary": "must not complete"}

    registry.register("test.echo", revoke_during_handler)
    runtime(session_factory, registry).run_once()
    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "executing"
        assert persisted.result is None


def test_run_once_limit_cannot_exceed_registered_worker_concurrency(
    session_factory,
) -> None:
    first = add_task(session_factory)
    second = add_task(session_factory)
    worker = runtime(session_factory, TaskHandlerRegistry())
    assert worker.run_once(limit=100) == 1
    with session_factory() as session:
        first_row = session.get(TaskRecord, first.id)
        second_row = session.get(TaskRecord, second.id)
        assert first_row is not None and second_row is not None
        assert sorted([first_row.status, second_row.status]) == ["accepted", "failed"]


def test_worker_scope_does_not_recover_expired_tasks_outside_its_allowlist(
    session_factory,
) -> None:
    task = add_task(session_factory, task_type="other.task")
    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        persisted.status = "executing"
        persisted.lease_owner = "stale-worker"
        persisted.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        persisted.lease_generation = 1
        persisted.attempt_count = 1
        session.commit()

    with session_factory() as session:
        _, token = register_worker_identity(
            session,
            worker_id="research-only",
            allowed_task_types=["test.echo"],
            max_concurrency=1,
            actor_id="test-operator",
        )
        session.commit()
    worker = WorkerRuntime(
        session_factory,
        worker_id="research-only",
        worker_token=token,
        concurrency=1,
        lease_seconds=3,
        heartbeat_interval_seconds=0.05,
    )
    assert worker.run_once() == 0
    with session_factory() as session:
        persisted = session.get(TaskRecord, task.id)
        assert persisted is not None
        assert persisted.status == "executing"
        assert persisted.lease_owner == "stale-worker"
