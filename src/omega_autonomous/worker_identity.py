"""Issue, authenticate, scope and revoke individual worker credentials."""

import hmac
import re
import secrets
from datetime import UTC, datetime
from hashlib import sha256

from omega_autonomous.models import AuditEventRecord
from omega_autonomous.worker_models import WorkerIdentityRecord
from sqlalchemy import select
from sqlalchemy.orm import Session

_WORKER_ID = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_TASK_TYPE = re.compile(r"^[a-z][a-z0-9_.-]{0,99}$")
_DUMMY_HASH = "0" * 64


class WorkerIdentityError(ValueError):
    """Base error for worker identity management."""


class WorkerAuthenticationError(WorkerIdentityError):
    """Raised when a worker credential is missing, invalid or revoked."""


class WorkerIdentityConflict(WorkerIdentityError):
    """Raised when a worker identity already exists."""


class WorkerIdentityNotFound(WorkerIdentityError):
    """Raised when a worker identity does not exist."""


def _token_hash(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def register_worker_identity(
    session: Session,
    *,
    worker_id: str,
    allowed_task_types: list[str],
    max_concurrency: int,
    actor_id: str,
) -> tuple[WorkerIdentityRecord, str]:
    if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
        raise ValueError(
            "worker_id must use lowercase letters, digits, dots, underscores or hyphens"
        )
    if not allowed_task_types or len(allowed_task_types) > 100:
        raise ValueError("allowed_task_types must contain 1-100 task types")
    if len(set(allowed_task_types)) != len(allowed_task_types) or any(
        not isinstance(item, str) or not _TASK_TYPE.fullmatch(item)
        for item in allowed_task_types
    ):
        raise ValueError(
            "allowed_task_types must be unique valid task type identifiers"
        )
    if (
        isinstance(max_concurrency, bool)
        or not isinstance(max_concurrency, int)
        or not 1 <= max_concurrency <= 32
    ):
        raise ValueError("max_concurrency must be between 1 and 32")
    if not actor_id or len(actor_id) > 200:
        raise ValueError("actor_id must contain 1-200 characters")
    if session.get(WorkerIdentityRecord, worker_id) is not None:
        raise WorkerIdentityConflict("Worker identity already exists")

    token = secrets.token_urlsafe(32)
    record = WorkerIdentityRecord(
        worker_id=worker_id,
        token_hash=_token_hash(token),
        allowed_task_types=sorted(allowed_task_types),
        max_concurrency=max_concurrency,
        created_by=actor_id,
    )
    session.add(record)
    session.flush()
    session.add(
        AuditEventRecord(
            event_type="worker.identity_created",
            actor=actor_id,
            resource_type="worker",
            resource_id=worker_id,
            details={
                "allowed_task_types": record.allowed_task_types,
                "max_concurrency": max_concurrency,
            },
        )
    )
    return record, token


def authenticate_worker(
    session: Session,
    worker_id: str,
    token: str,
    *,
    now: datetime | None = None,
) -> WorkerIdentityRecord:
    record = (
        session.scalar(
            select(WorkerIdentityRecord)
            .where(WorkerIdentityRecord.worker_id == worker_id)
            .with_for_update()
        )
        if worker_id
        else None
    )
    candidate = (
        _token_hash(token)
        if isinstance(token, str) and 1 <= len(token) <= 200
        else _DUMMY_HASH
    )
    expected = record.token_hash if record is not None else _DUMMY_HASH
    matches = hmac.compare_digest(candidate, expected)
    if record is None or not matches or record.revoked_at is not None:
        raise WorkerAuthenticationError("Worker authentication failed")
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("Worker authentication timestamp must be timezone-aware")
    record.last_authenticated_at = current
    session.flush()
    return record


def list_worker_identities(session: Session) -> list[WorkerIdentityRecord]:
    return list(
        session.scalars(
            select(WorkerIdentityRecord).order_by(
                WorkerIdentityRecord.created_at.desc()
            )
        ).all()
    )


def revoke_worker_identity(
    session: Session,
    worker_id: str,
    *,
    actor_id: str,
    now: datetime | None = None,
) -> WorkerIdentityRecord:
    if not actor_id or len(actor_id) > 200:
        raise ValueError("actor_id must contain 1-200 characters")
    record = session.scalar(
        select(WorkerIdentityRecord)
        .where(WorkerIdentityRecord.worker_id == worker_id)
        .with_for_update()
    )
    if record is None:
        raise WorkerIdentityNotFound("Worker identity not found")
    if record.revoked_at is None:
        current = now or datetime.now(UTC)
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("Worker revocation timestamp must be timezone-aware")
        record.revoked_at = current
        session.add(
            AuditEventRecord(
                event_type="worker.identity_revoked",
                actor=actor_id,
                resource_type="worker",
                resource_id=worker_id,
                details={"revoked_at": current.isoformat()},
            )
        )
        session.flush()
    return record


def rotate_worker_token(
    session: Session,
    worker_id: str,
    *,
    actor_id: str,
) -> tuple[WorkerIdentityRecord, str]:
    """Replace an active worker token; the previous token becomes invalid immediately."""
    if not actor_id or len(actor_id) > 200:
        raise ValueError("actor_id must contain 1-200 characters")
    record = session.scalar(
        select(WorkerIdentityRecord)
        .where(WorkerIdentityRecord.worker_id == worker_id)
        .with_for_update()
    )
    if record is None:
        raise WorkerIdentityNotFound("Worker identity not found")
    if record.revoked_at is not None:
        raise WorkerIdentityError("A revoked worker identity cannot be rotated")
    token = secrets.token_urlsafe(32)
    record.token_hash = _token_hash(token)
    session.add(
        AuditEventRecord(
            event_type="worker.identity_token_rotated",
            actor=actor_id,
            resource_type="worker",
            resource_id=worker_id,
            details={"rotated_at": datetime.now(UTC).isoformat()},
        )
    )
    session.flush()
    return record, token
