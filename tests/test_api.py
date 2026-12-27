from fastapi.testclient import TestClient

from omega_autonomous.main import app
from omega_autonomous.policy import PolicyDecision, evaluate_action

client = TestClient(app)


def test_liveness() -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_create_and_list_objective() -> None:
    created = client.post(
        "/v1/objectives",
        json={"description": "Research public documentation for an approved task."},
    )
    assert created.status_code == 201
    objective_id = created.json()["id"]

    listed = client.get("/v1/objectives")
    assert listed.status_code == 200
    assert any(item["id"] == objective_id for item in listed.json())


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
