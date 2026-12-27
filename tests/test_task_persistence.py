from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from omega_autonomous.models import Base, TaskRecord


def test_task_record_persists_durable_execution_metadata() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        task = TaskRecord(
            task_type="research",
            payload={"query": "official documentation"},
            created_by="test-operator",
            idempotency_key="task-request-001",
        )
        session.add(task)
        session.commit()

        stored = session.scalar(select(TaskRecord).where(TaskRecord.id == task.id))
        assert stored is not None
        assert stored.status == "accepted"
        assert stored.attempt_count == 0
        assert stored.max_attempts == 5
        assert stored.payload == {"query": "official documentation"}
        assert stored.idempotency_key == "task-request-001"
        assert stored.lease_owner is None
        assert stored.lease_expires_at is None

    Base.metadata.drop_all(engine)
    engine.dispose()


def test_task_idempotency_key_is_unique() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(
            TaskRecord(
                task_type="research",
                payload={"query": "first"},
                created_by="test-operator",
                idempotency_key="duplicate-key",
            )
        )
        session.commit()
        session.add(
            TaskRecord(
                task_type="research",
                payload={"query": "second"},
                created_by="test-operator",
                idempotency_key="duplicate-key",
            )
        )

        try:
            session.commit()
        except IntegrityError:
            session.rollback()
        else:
            raise AssertionError("Duplicate idempotency key was accepted")

    Base.metadata.drop_all(engine)
    engine.dispose()
