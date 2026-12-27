"""Independent structural verification for completed tasks.

This first verifier checks output structure, worker/verifier separation and
requested evidence shape. Domain-specific factual verification is registered
separately as specialist validators are implemented; structural checks alone
must not be represented as proof that external claims are true.
"""

from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from omega_autonomous.models import AuditEventRecord, TaskRecord, VerificationRecord
from omega_autonomous.task_state import TaskStatus


class VerificationError(ValueError):
    """Raised when a task is not eligible for independent verification."""


def _now(value: datetime | None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Verification timestamps must be timezone-aware")
    return current


def _validate_verifier(verifier_id: str) -> None:
    if not verifier_id or len(verifier_id) > 200 or verifier_id.strip() != verifier_id:
        raise ValueError("verifier_id must contain 1-200 non-whitespace-padded characters")


def _valid_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _valid_http_url(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _result_checks(task: TaskRecord) -> list[dict[str, object]]:
    result = task.result
    checks: list[dict[str, object]] = []

    is_object = isinstance(result, dict)
    checks.append(
        {
            "name": "result_is_object",
            "passed": is_object,
            "detail": "Task result must be a JSON object.",
        }
    )
    if not is_object:
        return checks

    summary = result.get("summary")
    checks.append(
        {
            "name": "summary_present",
            "passed": isinstance(summary, str) and bool(summary.strip()),
            "detail": "Result must contain a non-empty summary string.",
        }
    )
    checks.append(
        {
            "name": "no_reported_error",
            "passed": not result.get("error"),
            "detail": "Result must not contain a reported error.",
        }
    )

    expected_keys = task.payload.get("expected_output_keys", [])
    if expected_keys:
        valid_expected_keys = (
            isinstance(expected_keys, list)
            and all(isinstance(key, str) and key for key in expected_keys)
        )
        missing = (
            [key for key in expected_keys if key not in result]
            if valid_expected_keys
            else ["expected_output_keys must be a list of non-empty strings"]
        )
        checks.append(
            {
                "name": "expected_output_keys",
                "passed": valid_expected_keys and not missing,
                "detail": "All required output keys must be present."
                if not missing
                else f"Missing or invalid required keys: {missing}",
            }
        )

    requires_evidence = task.payload.get("requires_evidence", False)
    evidence_supplied = "evidence" in result
    if requires_evidence or evidence_supplied:
        evidence = result.get("evidence")
        valid_evidence = (
            isinstance(evidence, list)
            and bool(evidence)
            and all(
                isinstance(item, dict)
                and isinstance(item.get("source"), str)
                and bool(item["source"].strip())
                and _valid_timestamp(item.get("observed_at"))
                and _valid_http_url(item.get("url"))
                for item in evidence
            )
        )
        checks.append(
            {
                "name": "evidence_structure",
                "passed": valid_evidence,
                "detail": (
                    "Required evidence must be a non-empty list containing source, "
                    "observed_at and url for every item."
                ),
            }
        )

    return checks


def verify_task_result(
    session: Session,
    task_id: UUID,
    verifier_id: str,
    *,
    now: datetime | None = None,
) -> VerificationRecord:
    """Verify a completed task and persist an immutable evidence record.

    The verifier must differ from the worker that reported completion. The caller
    owns the transaction; task state, verification record and audit event commit
    or roll back together.
    """
    _validate_verifier(verifier_id)
    current = _now(now)
    task = session.scalar(
        select(TaskRecord).where(TaskRecord.id == task_id).with_for_update()
    )
    if task is None:
        raise VerificationError("Task does not exist")
    if task.status != TaskStatus.COMPLETED.value:
        raise VerificationError("Only completed tasks are eligible for verification")
    if not task.completed_by:
        raise VerificationError("Task completion has no worker attribution; independent verification is unsafe")
    if task.completed_by == verifier_id:
        raise VerificationError("The task worker cannot verify its own result")

    checks = _result_checks(task)
    passed = bool(checks) and all(item["passed"] is True for item in checks)
    failed_checks = [str(item["name"]) for item in checks if item["passed"] is not True]
    summary = (
        "All independent structural checks passed."
        if passed
        else f"Verification failed: {', '.join(failed_checks) or 'no valid checks were produced'}."
    )

    record = VerificationRecord(
        id=uuid4(),
        task_id=task.id,
        verifier_id=verifier_id,
        passed=passed,
        checks=checks,
        summary=summary,
        created_at=current,
    )
    session.add(record)

    if passed:
        task.status = TaskStatus.VERIFIED.value
        task.error_code = None
        task.error_message = None
        event_type = "task.verified"
    else:
        task.status = TaskStatus.FAILED.value
        task.error_code = "verification_failed"
        task.error_message = summary
        event_type = "task.verification_failed"
    task.updated_at = current

    session.add(
        AuditEventRecord(
            event_type=event_type,
            actor=f"verifier:{verifier_id}",
            resource_type="task",
            resource_id=str(task.id),
            details={
                "verification_id": str(record.id),
                "passed": passed,
                "failed_checks": failed_checks,
            },
        )
    )
    session.flush()
    return record
