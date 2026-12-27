import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from omega_autonomous.config import settings
from omega_autonomous.db import get_db
from omega_autonomous.main import app
from omega_autonomous.models import AuditEventRecord, Base
from omega_autonomous.policy import PolicyDecision, evaluate_action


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
