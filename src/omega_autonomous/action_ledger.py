"""Durable intent and outcome tracking for external side effects.

The ledger prevents duplicate local action creation and records uncertain outcomes.
It cannot provide exactly-once remote effects: callers must pass the persisted
provider idempotency key to a provider that explicitly supports deduplication.
Unknown outcomes are never automatically retried.
"""

import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from omega_autonomous.models import ActionRecord, AuditEventRecord, TaskRecord


class ActionLedgerError(ValueError):
    """Raised when an action transition is invalid or its task lease is stale."""


def _now(value: datetime | None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Action timestamps must be timezone-aware")
    return current


def _validate_text(value: str, field: str, maximum: int) -> None:
    if not value or len(value) > maximum or value.strip() != value:
        raise ValueError(f"{field} must contain 1-{maximum} non-whitespace-padded characters")


def payload_digest(payload: dict) -> str:
    """Hash canonical JSON so key reuse with a changed payload is rejected."""
    try:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("Action payload must be finite, JSON-serializable data") from exc
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _audit(session: Session, action: ActionRecord, event_type: str, actor: str, details: dict | None = None) -> None:
    session.add(
        AuditEventRecord(
            event_type=event_type,
            actor=actor,
            resource_type="action",
            resource_id=str(action.id),
            details={"status": action.status, **(details or {})},
        )
    )


def prepare_action(
    session: Session,
    task_id: UUID,
    action_key: str,
    provider: str,
    payload: dict,
    *,
    provider_idempotency_key: str | None = None,
) -> ActionRecord:
    """Persist an action intent. Repeated identical preparation returns the same row."""
    _validate_text(action_key, "action_key", 200)
    _validate_text(provider, "provider", 100)
    if provider_idempotency_key is not None:
        _validate_text(provider_idempotency_key, "provider_idempotency_key", 250)
    if not isinstance(payload, dict):
        raise TypeError("Action payload must be an object")
    digest = payload_digest(payload)
    existing = session.scalar(
        select(ActionRecord).where(
            ActionRecord.task_id == task_id,
            ActionRecord.action_key == action_key,
        )
    )
    if existing is not None:
        if existing.payload_hash != digest or existing.provider != provider:
            raise ActionLedgerError("Action key already exists with a different provider or payload")
        if existing.provider_idempotency_key != provider_idempotency_key:
            raise ActionLedgerError("Action key already exists with a different provider idempotency key")
        return existing
    if session.get(TaskRecord, task_id) is None:
        raise ActionLedgerError("Action task does not exist")
    action = ActionRecord(
        id=uuid4(),
        task_id=task_id,
        action_key=action_key,
        provider=provider,
        payload_hash=digest,
        payload=payload,
        provider_idempotency_key=provider_idempotency_key,
        status="prepared",
    )
    session.add(action)
    session.flush()
    _audit(session, action, "action.prepared", "action-ledger", {"action_key": action_key, "provider": provider})
    return action


def _current_task_lease(
    session: Session,
    action: ActionRecord,
    worker_id: str,
    lease_generation: int,
    now: datetime,
) -> TaskRecord:
    _validate_text(worker_id, "worker_id", 200)
    if isinstance(lease_generation, bool) or not isinstance(lease_generation, int) or lease_generation < 1:
        raise ValueError("lease_generation must be a positive integer")
    task = session.scalar(
        select(TaskRecord)
        .where(
            TaskRecord.id == action.task_id,
            TaskRecord.status == "executing",
            TaskRecord.lease_owner == worker_id,
            TaskRecord.lease_generation == lease_generation,
            TaskRecord.lease_expires_at > now,
        )
        .with_for_update()
    )
    if task is None:
        raise ActionLedgerError("Current task lease is missing, expired, or fenced")
    return task


def begin_action(
    session: Session,
    action_id: UUID,
    worker_id: str,
    lease_generation: int,
    *,
    now: datetime | None = None,
) -> ActionRecord:
    current = _now(now)
    action = session.scalar(select(ActionRecord).where(ActionRecord.id == action_id).with_for_update())
    if action is None:
        raise ActionLedgerError("Action does not exist")
    _current_task_lease(session, action, worker_id, lease_generation, current)
    if action.status != "prepared":
        raise ActionLedgerError("Only a prepared action can begin; uncertain actions require reconciliation")
    action.status = "executing"
    action.lease_owner = worker_id
    action.lease_generation = lease_generation
    action.updated_at = current
    _audit(session, action, "action.executing", f"worker:{worker_id}", {"lease_generation": lease_generation})
    session.flush()
    return action


def complete_action(
    session: Session,
    action_id: UUID,
    worker_id: str,
    lease_generation: int,
    outcome: dict,
    *,
    now: datetime | None = None,
) -> ActionRecord:
    if not isinstance(outcome, dict):
        raise TypeError("Action outcome must be an object")
    payload_digest(outcome)
    current = _now(now)
    action = session.scalar(select(ActionRecord).where(ActionRecord.id == action_id).with_for_update())
    if action is None:
        raise ActionLedgerError("Action does not exist")
    _current_task_lease(session, action, worker_id, lease_generation, current)
    if action.status != "executing" or action.lease_owner != worker_id or action.lease_generation != lease_generation:
        raise ActionLedgerError("Action is not executing under this worker lease")
    action.status = "completed"
    action.outcome = outcome
    action.error_code = None
    action.lease_owner = None
    action.lease_generation = None
    action.updated_at = current
    _audit(session, action, "action.completed", f"worker:{worker_id}")
    session.flush()
    return action


def fail_action(
    session: Session,
    action_id: UUID,
    worker_id: str,
    lease_generation: int,
    error_code: str,
    *,
    now: datetime | None = None,
) -> ActionRecord:
    """Record a definitive provider failure; this operation never schedules a retry."""
    _validate_text(error_code, "error_code", 100)
    current = _now(now)
    action = session.scalar(select(ActionRecord).where(ActionRecord.id == action_id).with_for_update())
    if action is None:
        raise ActionLedgerError("Action does not exist")
    _current_task_lease(session, action, worker_id, lease_generation, current)
    if action.status != "executing" or action.lease_owner != worker_id or action.lease_generation != lease_generation:
        raise ActionLedgerError("Action is not executing under this worker lease")
    action.status = "failed"
    action.error_code = error_code
    action.lease_owner = None
    action.lease_generation = None
    action.updated_at = current
    _audit(session, action, "action.failed", f"worker:{worker_id}", {"error_code": error_code})
    session.flush()
    return action


def recover_uncertain_actions(session: Session, *, now: datetime | None = None) -> list[ActionRecord]:
    """Move actions with lost task leases to unknown; never replay them automatically."""
    current = _now(now)
    actions = session.scalars(
        select(ActionRecord)
        .join(TaskRecord, TaskRecord.id == ActionRecord.task_id)
        .where(
            ActionRecord.status == "executing",
            or_(
                TaskRecord.status != "executing",
                TaskRecord.lease_owner != ActionRecord.lease_owner,
                TaskRecord.lease_generation != ActionRecord.lease_generation,
                TaskRecord.lease_expires_at.is_(None),
                TaskRecord.lease_expires_at <= current,
            ),
        )
        .with_for_update(skip_locked=True, of=ActionRecord)
    ).all()
    for action in actions:
        action.status = "unknown"
        action.error_code = "remote_outcome_unknown"
        action.lease_owner = None
        action.lease_generation = None
        action.updated_at = current
        _audit(
            session,
            action,
            "action.outcome_unknown",
            "action-recovery",
            {"reason": "task lease ended before action acknowledgement"},
        )
    session.flush()
    return list(actions)
