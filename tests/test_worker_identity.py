from datetime import UTC, datetime, timedelta

import pytest
from omega_autonomous.models import AuditEventRecord, Base
from omega_autonomous.worker_identity import (
    WorkerAuthenticationError,
    WorkerIdentityConflict,
    WorkerIdentityNotFound,
    authenticate_worker,
    list_worker_identities,
    register_worker_identity,
    revoke_worker_identity,
    rotate_worker_token,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_worker_token_is_stored_only_as_hash_and_authentication_updates_timestamp(
    session,
):
    record, token = register_worker_identity(
        session,
        worker_id="research-agent",
        allowed_task_types=["research.collect"],
        max_concurrency=2,
        actor_id="operator",
    )
    assert token != record.token_hash
    assert len(record.token_hash) == 64
    assert authenticate_worker(session, "research-agent", token) is record
    assert record.last_authenticated_at is not None
    assert list_worker_identities(session) == [record]


def test_invalid_unknown_and_revoked_worker_credentials_fail_closed(session):
    _record, token = register_worker_identity(
        session,
        worker_id="research-agent",
        allowed_task_types=["research.collect"],
        max_concurrency=1,
        actor_id="operator",
    )
    with pytest.raises(WorkerAuthenticationError):
        authenticate_worker(session, "research-agent", "wrong-token")
    with pytest.raises(WorkerAuthenticationError):
        authenticate_worker(session, "missing-agent", token)
    revoke_worker_identity(session, "research-agent", actor_id="operator")
    with pytest.raises(WorkerAuthenticationError):
        authenticate_worker(session, "research-agent", token)


def test_worker_identity_creation_is_unique_and_scopes_are_validated(session):
    register_worker_identity(
        session,
        worker_id="research-agent",
        allowed_task_types=["research.collect"],
        max_concurrency=1,
        actor_id="operator",
    )
    with pytest.raises(WorkerIdentityConflict):
        register_worker_identity(
            session,
            worker_id="research-agent",
            allowed_task_types=["research.collect"],
            max_concurrency=1,
            actor_id="operator",
        )
    for bad_scope in [[], ["Research.Read"], ["research.collect", "research.collect"]]:
        with pytest.raises(ValueError):
            register_worker_identity(
                session,
                worker_id="other-agent",
                allowed_task_types=bad_scope,
                max_concurrency=1,
                actor_id="operator",
            )


def test_worker_revocation_is_idempotent_and_audited(session):
    _record, _ = register_worker_identity(
        session,
        worker_id="research-agent",
        allowed_task_types=["research.collect"],
        max_concurrency=1,
        actor_id="operator",
    )
    now = datetime.now(UTC)
    first = revoke_worker_identity(
        session, "research-agent", actor_id="operator", now=now
    )
    second = revoke_worker_identity(
        session, "research-agent", actor_id="operator", now=now + timedelta(seconds=1)
    )
    assert first.revoked_at == second.revoked_at == now
    events = session.scalars(
        select(AuditEventRecord).where(AuditEventRecord.resource_id == "research-agent")
    ).all()
    assert [item.event_type for item in events].count("worker.identity_created") == 1
    assert [item.event_type for item in events].count("worker.identity_revoked") == 1
    with pytest.raises(WorkerIdentityNotFound):
        revoke_worker_identity(session, "unknown-agent", actor_id="operator")


def test_token_rotation_invalidates_old_token_and_returns_new_secret_once(session):
    _, original = register_worker_identity(
        session,
        worker_id="research-agent",
        allowed_task_types=["research.collect"],
        max_concurrency=1,
        actor_id="operator",
    )
    record, replacement = rotate_worker_token(
        session, "research-agent", actor_id="operator"
    )
    assert replacement != original
    assert authenticate_worker(session, "research-agent", replacement) is record
    with pytest.raises(WorkerAuthenticationError):
        authenticate_worker(session, "research-agent", original)
    revoke_worker_identity(session, "research-agent", actor_id="operator")
    with pytest.raises(ValueError, match="revoked"):
        rotate_worker_token(session, "research-agent", actor_id="operator")
