import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from omega_autonomous.agent_catalog import register_agent
from omega_autonomous.agent_models import AgentDefinitionVersionRecord
from omega_autonomous.models import AuditEventRecord, TaskRecord, VerificationRecord
from omega_autonomous.task_queue import claim_tasks

POSTGRES_URL = os.getenv("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="TEST_POSTGRES_URL is required for PostgreSQL integration tests"
)


@pytest.fixture
def postgres_engine():
    assert POSTGRES_URL is not None
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True)
    yield engine
    engine.dispose()


def test_postgres_audit_events_reject_update_and_delete(postgres_engine) -> None:
    event_id = uuid4()
    with Session(postgres_engine) as session:
        session.add(
            AuditEventRecord(
                id=event_id,
                event_type="integration.test",
                actor="ci",
                resource_type="test",
                resource_id=str(event_id),
                details={"immutable": True},
            )
        )
        session.commit()

    with Session(postgres_engine) as session:
        with pytest.raises(DBAPIError):
            session.execute(
                update(AuditEventRecord)
                .where(AuditEventRecord.id == event_id)
                .values(event_type="tampered")
            )
        session.rollback()

    with Session(postgres_engine) as session:
        with pytest.raises(DBAPIError):
            session.execute(delete(AuditEventRecord).where(AuditEventRecord.id == event_id))
        session.rollback()


def test_postgres_skip_locked_prevents_duplicate_worker_claims(postgres_engine) -> None:
    task_id = uuid4()
    now = datetime.now(UTC)
    with Session(postgres_engine) as setup:
        setup.add(
            TaskRecord(
                id=task_id,
                task_type="integration.test",
                status="accepted",
                payload={"test": True},
                created_by="ci",
                max_attempts=2,
                available_at=now - timedelta(seconds=1),
            )
        )
        setup.commit()

    try:
        with Session(postgres_engine) as first, Session(postgres_engine) as second:
            claimed_first = claim_tasks(first, "worker-one", now=now)
            claimed_second = claim_tasks(second, "worker-two", now=now)

            assert [task.id for task in claimed_first] == [task_id]
            assert claimed_second == []
            first.commit()
            second.commit()
    finally:
        with Session(postgres_engine) as cleanup:
            cleanup.execute(delete(TaskRecord).where(TaskRecord.id == task_id))
            cleanup.commit()



def test_postgres_verification_records_reject_update_and_delete(postgres_engine) -> None:
    with Session(postgres_engine) as session:
        task = TaskRecord(
            task_type="verification.integration",
            status="completed",
            payload={},
            result={"summary": "integration test"},
            created_by="ci",
            completed_by="worker-ci",
            max_attempts=1,
        )
        session.add(task)
        session.flush()
        record = VerificationRecord(
            task_id=task.id,
            verifier_id="qa-ci",
            passed=True,
            checks=[{"name": "summary_present", "passed": True}],
            summary="Append-only integration test.",
        )
        session.add(record)
        session.commit()
        record_id = record.id

    with Session(postgres_engine) as session:
        with pytest.raises(DBAPIError):
            session.execute(
                update(VerificationRecord)
                .where(VerificationRecord.id == record_id)
                .values(summary="tampered")
            )
        session.rollback()

    with Session(postgres_engine) as session:
        with pytest.raises(DBAPIError):
            session.execute(
                delete(VerificationRecord).where(VerificationRecord.id == record_id)
            )
        session.rollback()



def test_postgres_agent_definition_versions_reject_update_and_delete(postgres_engine) -> None:
    agent_id = f"history-test-{uuid4().hex}"
    with Session(postgres_engine) as session:
        register_agent(
            session,
            agent_id=agent_id,
            display_name="History Integration Agent",
            task_types=["integration.history"],
            actor_id="postgres-ci",
        )
        session.commit()
        version_id = session.scalar(
            select(AgentDefinitionVersionRecord.id).where(
                AgentDefinitionVersionRecord.agent_id == agent_id
            )
        )

    with Session(postgres_engine) as session:
        with pytest.raises(DBAPIError):
            session.execute(
                update(AgentDefinitionVersionRecord)
                .where(AgentDefinitionVersionRecord.id == version_id)
                .values(display_name="tampered")
            )
        session.rollback()

    with Session(postgres_engine) as session:
        with pytest.raises(DBAPIError):
            session.execute(
                delete(AgentDefinitionVersionRecord).where(
                    AgentDefinitionVersionRecord.id == version_id
                )
            )
        session.rollback()
