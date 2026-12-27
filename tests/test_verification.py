from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from omega_autonomous.models import AuditEventRecord, Base, TaskRecord, VerificationRecord
from omega_autonomous.verification import VerificationError, verify_task_result


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def add_completed_task(
    session: Session,
    *,
    result: dict | None = None,
    payload: dict | None = None,
    completed_by: str | None = "worker-a",
    status: str = "completed",
) -> TaskRecord:
    task = TaskRecord(
        task_type="research",
        status=status,
        payload=payload or {},
        result=result if result is not None else {"summary": "Collected source material."},
        created_by="api-service",
        completed_by=completed_by,
        max_attempts=2,
    )
    session.add(task)
    session.flush()
    return task


def test_independent_verifier_marks_structurally_valid_result_verified(
    session: Session,
) -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    task = add_completed_task(session)

    record = verify_task_result(session, task.id, "qa-agent", now=now)

    assert record.passed is True
    assert task.status == "verified"
    assert record.verifier_id == "qa-agent"
    assert {item["name"] for item in record.checks} == {
        "result_is_object",
        "summary_present",
        "no_reported_error",
    }
    event = session.scalar(
        select(AuditEventRecord).where(AuditEventRecord.resource_id == str(task.id))
    )
    assert event is not None
    assert event.event_type == "task.verified"
    assert event.actor == "verifier:qa-agent"
    assert event.details["verification_id"] == str(record.id)


def test_worker_cannot_verify_its_own_result(session: Session) -> None:
    task = add_completed_task(session, completed_by="worker-a")

    with pytest.raises(VerificationError, match="cannot verify its own result"):
        verify_task_result(session, task.id, "worker-a")


def test_missing_summary_fails_verification_and_records_reason(session: Session) -> None:
    task = add_completed_task(session, result={"answer": "42"})

    record = verify_task_result(session, task.id, "qa-agent")

    assert record.passed is False
    assert task.status == "failed"
    assert task.error_code == "verification_failed"
    assert "summary_present" in record.summary


def test_required_evidence_must_have_source_timestamp_and_url(session: Session) -> None:
    task = add_completed_task(
        session,
        payload={"requires_evidence": True},
        result={"summary": "Research complete.", "evidence": [{"source": "Official site"}]},
    )

    record = verify_task_result(session, task.id, "qa-agent")

    assert record.passed is False
    assert task.status == "failed"
    assert any(
        item["name"] == "evidence_structure" and item["passed"] is False
        for item in record.checks
    )


def test_valid_required_evidence_and_expected_keys_pass(session: Session) -> None:
    task = add_completed_task(
        session,
        payload={"requires_evidence": True, "expected_output_keys": ["summary", "evidence"]},
        result={
            "summary": "Research complete.",
            "evidence": [
                {
                    "source": "Official documentation",
                    "observed_at": "2026-12-27T11:00:00Z",
                    "url": "https://example.com/docs",
                }
            ],
        },
    )

    record = verify_task_result(session, task.id, "qa-agent")

    assert record.passed is True
    assert task.status == "verified"


def test_only_completed_tasks_can_be_verified(session: Session) -> None:
    task = add_completed_task(session, status="executing")

    with pytest.raises(VerificationError, match="Only completed tasks"):
        verify_task_result(session, task.id, "qa-agent")


def test_missing_task_cannot_be_verified(session: Session) -> None:
    with pytest.raises(VerificationError, match="does not exist"):
        verify_task_result(session, uuid4(), "qa-agent")



def test_task_without_worker_attribution_cannot_be_verified(session: Session) -> None:
    task = add_completed_task(session, completed_by=None)

    with pytest.raises(VerificationError, match="no worker attribution"):
        verify_task_result(session, task.id, "qa-agent")



def test_evidence_rejects_naive_timestamps_and_non_http_urls(session: Session) -> None:
    task = add_completed_task(
        session,
        payload={"requires_evidence": True},
        result={
            "summary": "Research complete.",
            "evidence": [
                {
                    "source": "Untrusted source",
                    "observed_at": "2026-12-27 12:00:00",
                    "url": "javascript:alert(1)",
                }
            ],
        },
    )

    record = verify_task_result(session, task.id, "qa-agent")

    assert record.passed is False
    evidence_check = next(
        item for item in record.checks if item["name"] == "evidence_structure"
    )
    assert evidence_check["passed"] is False
