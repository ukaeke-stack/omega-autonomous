"""Transactional outbox leasing and delivery-state operations.

The outbox is persisted in the same database transaction as the task it announces.
A dispatcher can safely poll it after commit; external consumers must still use
event_key as an idempotency key because delivery is at-least-once.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from omega_autonomous.models import AuditEventRecord, OutboxEventRecord


class OutboxError(ValueError):
    """Raised when an outbox event cannot be changed by the supplied dispatcher."""


def _now(value: datetime | None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Outbox timestamps must be timezone-aware")
    return current


def _validate_dispatcher(dispatcher_id: str) -> None:
    if not dispatcher_id or len(dispatcher_id) > 200 or dispatcher_id.strip() != dispatcher_id:
        raise ValueError("dispatcher_id must contain 1-200 non-whitespace-padded characters")


def _validate_lease_generation(lease_generation: int) -> None:
    if (
        isinstance(lease_generation, bool)
        or not isinstance(lease_generation, int)
        or lease_generation < 1
    ):
        raise ValueError("lease_generation must be a positive integer")


def _audit(
    session: Session,
    event_type: str,
    dispatcher_id: str,
    event: OutboxEventRecord,
    details: dict | None = None,
) -> None:
    session.add(
        AuditEventRecord(
            event_type=event_type,
            actor=f"dispatcher:{dispatcher_id}",
            resource_type="outbox_event",
            resource_id=str(event.id),
            details={"status": event.status, **(details or {})},
        )
    )


def claim_outbox_events(
    session: Session,
    dispatcher_id: str,
    *,
    limit: int = 20,
    lease_seconds: int = 60,
    now: datetime | None = None,
) -> list[OutboxEventRecord]:
    """Lease available events without committing the caller's transaction."""
    _validate_dispatcher(dispatcher_id)
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if not 1 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 1 and 3600")
    current = _now(now)

    expired = session.scalars(
        select(OutboxEventRecord)
        .where(
            OutboxEventRecord.status == "leased",
            OutboxEventRecord.lease_expires_at.is_not(None),
            OutboxEventRecord.lease_expires_at <= current,
        )
        .with_for_update(skip_locked=True, of=OutboxEventRecord)
    ).all()
    for event in expired:
        if event.attempt_count >= event.max_attempts:
            event.status = "failed"
            event.last_error = "Dispatcher lease expired after maximum delivery attempts"
        else:
            event.status = "pending"
            event.available_at = current
            event.last_error = "Dispatcher lease expired; event returned to outbox"
        event.lease_owner = None
        event.lease_expires_at = None
        event.updated_at = current
        _audit(session, "outbox.lease_expired", dispatcher_id, event)

    ready = session.scalars(
        select(OutboxEventRecord)
        .where(
            OutboxEventRecord.status == "pending",
            OutboxEventRecord.available_at <= current,
            OutboxEventRecord.attempt_count < OutboxEventRecord.max_attempts,
        )
        .order_by(OutboxEventRecord.created_at, OutboxEventRecord.id)
        .limit(limit)
        .with_for_update(skip_locked=True, of=OutboxEventRecord)
    ).all()

    expiry = current + timedelta(seconds=lease_seconds)
    for event in ready:
        event.status = "leased"
        event.attempt_count += 1
        event.lease_generation += 1
        event.lease_owner = dispatcher_id
        event.lease_expires_at = expiry
        event.updated_at = current
        _audit(
            session,
            "outbox.claimed",
            dispatcher_id,
            event,
            {
                "lease_expires_at": expiry.isoformat(),
                "event_key": event.event_key,
                "lease_generation": event.lease_generation,
            },
        )
    session.flush()
    return list(ready)


def renew_outbox_lease(
    session: Session,
    event_id: UUID,
    dispatcher_id: str,
    *,
    lease_generation: int,
    lease_seconds: int = 60,
    now: datetime | None = None,
) -> OutboxEventRecord:
    _validate_dispatcher(dispatcher_id)
    _validate_lease_generation(lease_generation)
    if not 1 <= lease_seconds <= 3600:
        raise ValueError("lease_seconds must be between 1 and 3600")
    current = _now(now)
    event = session.scalar(
        select(OutboxEventRecord)
        .where(
            OutboxEventRecord.id == event_id,
            OutboxEventRecord.status == "leased",
            OutboxEventRecord.lease_owner == dispatcher_id,
            OutboxEventRecord.lease_generation == lease_generation,
            OutboxEventRecord.lease_expires_at > current,
        )
        .with_for_update()
    )
    if event is None:
        raise OutboxError("Outbox lease is missing, expired, or owned by another dispatcher")
    event.lease_expires_at = current + timedelta(seconds=lease_seconds)
    event.updated_at = current
    _audit(
        session,
        "outbox.lease_renewed",
        dispatcher_id,
        event,
        {
            "lease_expires_at": event.lease_expires_at.isoformat(),
            "lease_generation": lease_generation,
        },
    )
    session.flush()
    return event


def mark_outbox_published(
    session: Session,
    event_id: UUID,
    dispatcher_id: str,
    *,
    lease_generation: int,
    now: datetime | None = None,
) -> OutboxEventRecord:
    _validate_dispatcher(dispatcher_id)
    _validate_lease_generation(lease_generation)
    current = _now(now)
    event = session.scalar(
        select(OutboxEventRecord)
        .where(
            OutboxEventRecord.id == event_id,
            OutboxEventRecord.status == "leased",
            OutboxEventRecord.lease_owner == dispatcher_id,
            OutboxEventRecord.lease_generation == lease_generation,
            OutboxEventRecord.lease_expires_at > current,
        )
        .with_for_update()
    )
    if event is None:
        raise OutboxError("Outbox lease is missing, expired, or owned by another dispatcher")
    event.status = "published"
    event.published_at = current
    event.lease_owner = None
    event.lease_expires_at = None
    event.last_error = None
    event.updated_at = current
    _audit(
        session,
        "outbox.published",
        dispatcher_id,
        event,
        {"event_key": event.event_key, "lease_generation": lease_generation},
    )
    session.flush()
    return event


def fail_outbox_event(
    session: Session,
    event_id: UUID,
    dispatcher_id: str,
    *,
    lease_generation: int,
    error: str,
    base_backoff_seconds: int = 5,
    max_backoff_seconds: int = 300,
    retryable: bool = True,
    now: datetime | None = None,
) -> OutboxEventRecord:
    _validate_dispatcher(dispatcher_id)
    _validate_lease_generation(lease_generation)
    if not error or len(error) > 4000:
        raise ValueError("error must contain 1-4000 characters")
    if base_backoff_seconds < 1 or max_backoff_seconds < base_backoff_seconds:
        raise ValueError("backoff limits must be positive and maximum must be >= base")
    current = _now(now)
    event = session.scalar(
        select(OutboxEventRecord)
        .where(
            OutboxEventRecord.id == event_id,
            OutboxEventRecord.status == "leased",
            OutboxEventRecord.lease_owner == dispatcher_id,
            OutboxEventRecord.lease_generation == lease_generation,
            OutboxEventRecord.lease_expires_at > current,
        )
        .with_for_update()
    )
    if event is None:
        raise OutboxError("Outbox lease is missing, expired, or owned by another dispatcher")

    event.last_error = error
    retry = retryable and event.attempt_count < event.max_attempts
    if retry:
        delay = min(
            base_backoff_seconds * (2 ** max(event.attempt_count - 1, 0)),
            max_backoff_seconds,
        )
        event.status = "pending"
        event.available_at = current + timedelta(seconds=delay)
    else:
        event.status = "failed"
    event.lease_owner = None
    event.lease_expires_at = None
    event.updated_at = current
    _audit(
        session,
        "outbox.retry_scheduled" if retry else "outbox.failed",
        dispatcher_id,
        event,
        {
            "error": error,
            "available_at": event.available_at.isoformat() if retry else None,
            "lease_generation": lease_generation,
        },
    )
    session.flush()
    return event
