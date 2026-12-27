from fastapi import FastAPI

from omega_autonomous.config import settings
from omega_autonomous.domain import Objective, ObjectiveCreate
from omega_autonomous.policy import PolicyDecision, evaluate_action

app = FastAPI(title=settings.app_name, version="0.1.0")

# Temporary development-only store. Replace with PostgreSQL before enabling
# multiple API workers, durable workflows, or production traffic.
_objectives: dict[str, Objective] = {}


@app.get("/health/live", tags=["health"])
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/objectives", response_model=Objective, status_code=201, tags=["objectives"])
def create_objective(payload: ObjectiveCreate) -> Objective:
    objective = Objective(**payload.model_dump())
    _objectives[str(objective.id)] = objective
    return objective


@app.get("/v1/objectives", response_model=list[Objective], tags=["objectives"])
def list_objectives() -> list[Objective]:
    return list(_objectives.values())


@app.get("/v1/policy/evaluate", tags=["governance"])
def policy_evaluate(action: str) -> dict[str, str]:
    decision = evaluate_action(action, spending_enabled=settings.spending_enabled)
    return {"action": action, "decision": decision.value}
