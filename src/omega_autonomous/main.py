from typing import Annotated

from fastapi import Depends, FastAPI, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from omega_autonomous.auth import require_api_key
from omega_autonomous.config import settings
from omega_autonomous.db import get_db
from omega_autonomous.domain import ObjectiveCreate, ObjectiveRead, ObjectiveStatus
from omega_autonomous.models import AuditEventRecord, ObjectiveRecord
from omega_autonomous.policy import evaluate_action

app = FastAPI(title=settings.app_name, version="0.2.0")


@app.get("/health/live", tags=["health"])
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/v1/objectives",
    response_model=ObjectiveRead,
    status_code=201,
    tags=["objectives"],
    dependencies=[Depends(require_api_key)],
)
def create_objective(
    payload: ObjectiveCreate,
    db: Annotated[Session, Depends(get_db)],
) -> ObjectiveRecord:
    objective = ObjectiveRecord(
        description=payload.description,
        requested_by=payload.requested_by,
        status=ObjectiveStatus.QUEUED.value,
    )
    db.add(objective)
    db.flush()
    db.add(
        AuditEventRecord(
            event_type="objective.created",
            actor="api-service",
            resource_type="objective",
            resource_id=str(objective.id),
            details={
                "status": ObjectiveStatus.QUEUED.value,
                "requested_by": payload.requested_by,
            },
        )
    )
    db.commit()
    db.refresh(objective)
    return objective


@app.get(
    "/v1/objectives",
    response_model=list[ObjectiveRead],
    tags=["objectives"],
    dependencies=[Depends(require_api_key)],
)
def list_objectives(db: Annotated[Session, Depends(get_db)]) -> list[ObjectiveRecord]:
    statement = select(ObjectiveRecord).order_by(ObjectiveRecord.created_at.desc())
    return list(db.scalars(statement).all())


@app.get(
    "/v1/policy/evaluate",
    tags=["governance"],
    dependencies=[Depends(require_api_key)],
)
def policy_evaluate(
    action: Annotated[str, Query(min_length=1, max_length=200)],
) -> dict[str, str]:
    decision = evaluate_action(action, spending_enabled=settings.spending_enabled)
    return {"action": action, "decision": decision.value}
