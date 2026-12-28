from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from omega_autonomous.config import settings
from omega_autonomous.db import get_db
from omega_autonomous.main import app
from omega_autonomous.models import (
    AuditEventRecord,
    Base,
    OutboxEventRecord,
    TaskRecord,
)
from omega_autonomous.policy import PolicyDecision, evaluate_action
from omega_autonomous.worker_identity import (
    WorkerAuthenticationError,
    authenticate_worker,
)
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "api_key", SecretStr("test-api-key"))
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    test_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db():
        db = test_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


AUTH = {"X-API-Key": "test-api-key"}


def test_liveness_is_public(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_objective_is_persisted_and_listed(client: TestClient) -> None:
    created = client.post(
        "/v1/objectives",
        headers=AUTH,
        json={"description": "Research public documentation for an approved task."},
    )
    assert created.status_code == 201
    objective_id = created.json()["id"]

    listed = client.get("/v1/objectives", headers=AUTH)
    assert listed.status_code == 200
    assert any(item["id"] == objective_id for item in listed.json())


def test_objective_creation_writes_audit_event_atomically(client: TestClient) -> None:
    response = client.post(
        "/v1/objectives",
        headers=AUTH,
        json={
            "description": "Record a durable creation event.",
            "requested_by": "operator",
        },
    )
    assert response.status_code == 201
    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        event = db.scalar(
            select(AuditEventRecord).where(
                AuditEventRecord.resource_id == response.json()["id"]
            )
        )
        assert event is not None
        assert event.event_type == "objective.created"
        assert event.actor == "api-service"
        assert event.details == {
            "status": "queued",
            "requested_by": "operator",
        }
    finally:
        db_generator.close()


def test_protected_endpoint_rejects_missing_api_key(client: TestClient) -> None:
    response = client.get("/v1/objectives")
    assert response.status_code == 401


def test_protected_endpoint_rejects_wrong_api_key(client: TestClient) -> None:
    response = client.get("/v1/objectives", headers={"X-API-Key": "incorrect"})
    assert response.status_code == 401


def test_protected_endpoint_fails_closed_without_configured_key(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "api_key", None)
    response = client.get("/v1/objectives", headers=AUTH)
    assert response.status_code == 503


def test_objective_validation_rejects_short_description(client: TestClient) -> None:
    response = client.post(
        "/v1/objectives",
        headers=AUTH,
        json={"description": "no"},
    )
    assert response.status_code == 422


def test_allowlisted_read_only_action() -> None:
    assert evaluate_action("public_research.read") is PolicyDecision.ALLOW


def test_restricted_side_effect_requires_approval() -> None:
    assert evaluate_action("social.post") is PolicyDecision.REQUIRE_APPROVAL


def test_unknown_action_is_denied() -> None:
    assert evaluate_action("arbitrary.action") is PolicyDecision.DENY


def test_prohibited_action_is_denied() -> None:
    assert evaluate_action("security_policy.modify") is PolicyDecision.DENY


def test_spending_is_disabled_by_default() -> None:
    assert evaluate_action("spending.purchase") is PolicyDecision.DENY


def test_task_submission_is_idempotent_and_creates_outbox_atomically(
    client: TestClient,
) -> None:
    payload = {"task_type": "research", "payload": {"query": "official API docs"}}
    first = client.post(
        "/v1/tasks",
        headers={**AUTH, "Idempotency-Key": "research-docs-001"},
        json=payload,
    )
    duplicate = client.post(
        "/v1/tasks",
        headers={**AUTH, "Idempotency-Key": "research-docs-001"},
        json=payload,
    )

    assert first.status_code == 201
    assert duplicate.status_code == 200
    assert first.json()["id"] == duplicate.json()["id"]
    assert first.json()["status"] == "accepted"

    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        task = db.get(TaskRecord, UUID(first.json()["id"]))
        outbox = db.scalars(
            select(OutboxEventRecord).where(
                OutboxEventRecord.aggregate_id == first.json()["id"]
            )
        ).all()
        audit = db.scalars(
            select(AuditEventRecord).where(
                AuditEventRecord.resource_id == first.json()["id"]
            )
        ).all()
        assert task is not None
        assert len(outbox) == 1
        assert outbox[0].event_key == f"task.accepted:{task.id}"
        assert {item.event_type for item in audit} == {"task.accepted"}
    finally:
        db_generator.close()


def test_task_can_be_retrieved_and_cancelled_before_execution(
    client: TestClient,
) -> None:
    created = client.post(
        "/v1/tasks",
        headers=AUTH,
        json={"task_type": "research", "payload": {"query": "cancel me"}},
    )
    assert created.status_code == 201
    task_id = created.json()["id"]

    retrieved = client.get(f"/v1/tasks/{task_id}", headers=AUTH)
    assert retrieved.status_code == 200
    assert retrieved.json()["status"] == "accepted"

    cancelled = client.post(f"/v1/tasks/{task_id}/cancel", headers=AUTH)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    repeated = client.post(f"/v1/tasks/{task_id}/cancel", headers=AUTH)
    assert repeated.status_code == 409


def test_idempotency_key_cannot_be_reused_for_different_task(
    client: TestClient,
) -> None:
    headers = {**AUTH, "Idempotency-Key": "research-docs-002"}
    first = client.post(
        "/v1/tasks",
        headers=headers,
        json={"task_type": "research", "payload": {"query": "first query"}},
    )
    conflicting = client.post(
        "/v1/tasks",
        headers=headers,
        json={"task_type": "research", "payload": {"query": "different query"}},
    )

    assert first.status_code == 201
    assert conflicting.status_code == 409


def test_running_task_cancellation_is_a_cooperative_request(client: TestClient) -> None:
    created = client.post(
        "/v1/tasks",
        headers=AUTH,
        json={"task_type": "research", "payload": {"query": "long task"}},
    )
    assert created.status_code == 201
    task_id = created.json()["id"]

    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        task = db.get(TaskRecord, UUID(task_id))
        assert task is not None
        task.status = "executing"
        task.attempt_count = 1
        task.lease_owner = "worker-test"
        task.lease_expires_at = datetime.now(UTC) + timedelta(minutes=2)
        db.commit()
    finally:
        db_generator.close()

    cancelled = client.post(f"/v1/tasks/{task_id}/cancel", headers=AUTH)
    assert cancelled.status_code == 202
    assert cancelled.json()["status"] == "executing"
    assert cancelled.json()["cancellation_requested_at"] is not None


def test_worker_identity_issues_one_time_token_and_hides_it_from_listing(
    client: TestClient,
) -> None:
    created = client.post(
        "/v1/workers",
        headers=AUTH,
        json={
            "worker_id": "research-agent",
            "allowed_task_types": ["research.collect", "research.summarise"],
            "max_concurrency": 3,
        },
    )
    assert created.status_code == 201
    body = created.json()
    token = body["token"]
    assert len(token) >= 40
    assert body["worker_id"] == "research-agent"
    assert "token_hash" not in body

    listed = client.get("/v1/workers", headers=AUTH)
    assert listed.status_code == 200
    assert listed.json()[0]["worker_id"] == "research-agent"
    assert "token" not in listed.json()[0]
    assert "token_hash" not in listed.json()[0]

    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        identity = authenticate_worker(db, "research-agent", token)
        assert identity.allowed_task_types == ["research.collect", "research.summarise"]
        assert identity.last_authenticated_at is not None
    finally:
        db_generator.close()

    revoked = client.post("/v1/workers/research-agent/revoke", headers=AUTH)
    assert revoked.status_code == 200
    assert revoked.json()["revoked_at"] is not None

    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        with pytest.raises(WorkerAuthenticationError):
            authenticate_worker(db, "research-agent", token)
    finally:
        db_generator.close()


def test_worker_identity_management_requires_admin_api_key(client: TestClient) -> None:
    response = client.post(
        "/v1/workers",
        json={
            "worker_id": "research-agent",
            "allowed_task_types": ["research.collect"],
        },
    )
    assert response.status_code == 401


def test_worker_identity_rejects_invalid_scopes_and_duplicate_ids(
    client: TestClient,
) -> None:
    invalid = client.post(
        "/v1/workers",
        headers=AUTH,
        json={"worker_id": "research-agent", "allowed_task_types": ["Research.All"]},
    )
    assert invalid.status_code == 422
    valid_payload = {
        "worker_id": "research-agent",
        "allowed_task_types": ["research.collect"],
    }
    assert (
        client.post("/v1/workers", headers=AUTH, json=valid_payload).status_code == 201
    )
    duplicate = client.post("/v1/workers", headers=AUTH, json=valid_payload)
    assert duplicate.status_code == 409


def test_revoking_unknown_worker_returns_not_found(client: TestClient) -> None:
    response = client.post("/v1/workers/unknown-worker/revoke", headers=AUTH)
    assert response.status_code == 404


def test_worker_token_rotation_invalidates_previous_token(client: TestClient) -> None:
    payload = {
        "worker_id": "rotation-agent",
        "allowed_task_types": ["research.collect"],
    }
    created = client.post("/v1/workers", headers=AUTH, json=payload)
    assert created.status_code == 201
    old_token = created.json()["token"]
    rotated = client.post("/v1/workers/rotation-agent/rotate-token", headers=AUTH)
    assert rotated.status_code == 200
    new_token = rotated.json()["token"]
    assert new_token != old_token
    db_generator = app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        with pytest.raises(WorkerAuthenticationError):
            authenticate_worker(db, "rotation-agent", old_token)
        assert (
            authenticate_worker(db, "rotation-agent", new_token).worker_id
            == "rotation-agent"
        )
    finally:
        db_generator.close()
