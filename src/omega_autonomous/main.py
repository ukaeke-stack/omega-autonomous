from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, status
from omega_autonomous.auth import require_api_key
from omega_autonomous.config import settings
from omega_autonomous.db import get_db
from omega_autonomous.domain import (
    ObjectiveCreate,
    ObjectiveRead,
    ObjectiveStatus,
    TaskCreate,
    TaskRead,
    WorkerIdentityCreate,
    WorkerIdentityIssued,
    WorkerIdentityRead,
)
from omega_autonomous.models import (
    AuditEventRecord,
    ObjectiveRecord,
    OutboxEventRecord,
    TaskRecord,
)
from omega_autonomous.policy import evaluate_action
from omega_autonomous.task_state import TaskStatus
from omega_autonomous.worker_identity import (
    WorkerIdentityConflict,
    WorkerIdentityNotFound,
    list_worker_identities,
    register_worker_identity,
    revoke_worker_identity,
    rotate_worker_token,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

app = FastAPI(title=settings.app_name, version="0.2.0")


def _idempotency_matches(task: TaskRecord, payload: TaskCreate) -> bool:
    return (
        task.task_type == payload.task_type
        and task.payload == payload.payload
        and task.max_attempts == payload.max_attempts
        and task.deadline_at == payload.deadline_at
    )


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


@app.post(
    "/v1/tasks",
    response_model=TaskRead,
    status_code=status.HTTP_201_CREATED,
    tags=["tasks"],
    dependencies=[Depends(require_api_key)],
)
def create_task(
    payload: TaskCreate,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=200)
    ] = None,
) -> TaskRecord:
    """Persist a task and its dispatch event atomically."""
    if payload.deadline_at is not None:
        if (
            payload.deadline_at.tzinfo is None
            or payload.deadline_at.utcoffset() is None
        ):
            raise HTTPException(
                status_code=422, detail="deadline_at must include a timezone"
            )
        if payload.deadline_at <= datetime.now(UTC):
            raise HTTPException(
                status_code=422, detail="deadline_at must be in the future"
            )

    if idempotency_key:
        existing = db.scalar(
            select(TaskRecord).where(TaskRecord.idempotency_key == idempotency_key)
        )
        if existing is not None:
            if not _idempotency_matches(existing, payload):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency-Key was already used with a different task request",
                )
            response.status_code = status.HTTP_200_OK
            return existing

    task = TaskRecord(
        task_type=payload.task_type,
        payload=payload.payload,
        created_by="api-service",
        idempotency_key=idempotency_key,
        max_attempts=payload.max_attempts,
        deadline_at=payload.deadline_at,
        status=TaskStatus.ACCEPTED.value,
    )
    db.add(task)
    db.flush()
    db.add(
        OutboxEventRecord(
            event_key=f"task.accepted:{task.id}",
            event_type="task.accepted",
            aggregate_type="task",
            aggregate_id=str(task.id),
            payload={"task_id": str(task.id), "task_type": task.task_type},
            status="pending",
        )
    )
    db.add(
        AuditEventRecord(
            event_type="task.accepted",
            actor="api-service",
            resource_type="task",
            resource_id=str(task.id),
            details={"task_type": task.task_type, "max_attempts": task.max_attempts},
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key:
            existing = db.scalar(
                select(TaskRecord).where(TaskRecord.idempotency_key == idempotency_key)
            )
            if existing is not None:
                if not _idempotency_matches(existing, payload):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Idempotency-Key was already used with a different task request",
                    )
                response.status_code = status.HTTP_200_OK
                return existing
        raise
    db.refresh(task)
    return task


@app.get(
    "/v1/tasks/{task_id}",
    response_model=TaskRead,
    tags=["tasks"],
    dependencies=[Depends(require_api_key)],
)
def get_task(task_id: UUID, db: Annotated[Session, Depends(get_db)]) -> TaskRecord:
    task = db.get(TaskRecord, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@app.post(
    "/v1/tasks/{task_id}/cancel",
    response_model=TaskRead,
    tags=["tasks"],
    dependencies=[Depends(require_api_key)],
)
def cancel_task(
    task_id: UUID,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> TaskRecord:
    task = db.scalar(
        select(TaskRecord).where(TaskRecord.id == task_id).with_for_update()
    )
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status == TaskStatus.ACCEPTED.value:
        task.status = TaskStatus.CANCELLED.value
        task.cancellation_requested_at = datetime.now(UTC)
        event_type = "task.cancelled"
    elif task.status == TaskStatus.EXECUTING.value:
        if task.cancellation_requested_at is None:
            task.cancellation_requested_at = datetime.now(UTC)
        event_type = "task.cancellation_requested"
        response.status_code = status.HTTP_202_ACCEPTED
    else:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Task cannot be cancelled from state '{task.status}'",
        )

    task.updated_at = datetime.now(UTC)
    db.add(
        AuditEventRecord(
            event_type=event_type,
            actor="api-service",
            resource_type="task",
            resource_id=str(task.id),
            details={"status": task.status},
        )
    )
    db.commit()
    db.refresh(task)
    return task


@app.post(
    "/v1/workers",
    response_model=WorkerIdentityIssued,
    status_code=status.HTTP_201_CREATED,
    tags=["workers"],
    dependencies=[Depends(require_api_key)],
)
def create_worker_identity(
    payload: WorkerIdentityCreate,
    db: Annotated[Session, Depends(get_db)],
) -> WorkerIdentityIssued:
    """Issue a one-time credential for a least-privilege worker identity."""
    try:
        record, token = register_worker_identity(
            db,
            worker_id=payload.worker_id,
            allowed_task_types=payload.allowed_task_types,
            max_concurrency=payload.max_concurrency,
            actor_id="api-service",
        )
        db.commit()
    except WorkerIdentityConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Worker identity already exists"
        ) from exc
    return WorkerIdentityIssued(
        **WorkerIdentityRead.model_validate(record).model_dump(), token=token
    )


@app.get(
    "/v1/workers",
    response_model=list[WorkerIdentityRead],
    tags=["workers"],
    dependencies=[Depends(require_api_key)],
)
def get_worker_identities(
    db: Annotated[Session, Depends(get_db)],
) -> list[WorkerIdentityRead]:
    return [
        WorkerIdentityRead.model_validate(item) for item in list_worker_identities(db)
    ]


@app.post(
    "/v1/workers/{worker_id}/revoke",
    response_model=WorkerIdentityRead,
    tags=["workers"],
    dependencies=[Depends(require_api_key)],
)
def revoke_worker(
    worker_id: str, db: Annotated[Session, Depends(get_db)]
) -> WorkerIdentityRead:
    try:
        record = revoke_worker_identity(db, worker_id, actor_id="api-service")
        db.commit()
    except WorkerIdentityNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return WorkerIdentityRead.model_validate(record)


@app.post(
    "/v1/workers/{worker_id}/rotate-token",
    response_model=WorkerIdentityIssued,
    tags=["workers"],
    dependencies=[Depends(require_api_key)],
)
def rotate_worker_credential(
    worker_id: str, db: Annotated[Session, Depends(get_db)]
) -> WorkerIdentityIssued:
    """Rotate an active worker token; the previous token is invalidated immediately."""
    try:
        record, token = rotate_worker_token(db, worker_id, actor_id="api-service")
        db.commit()
    except WorkerIdentityNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return WorkerIdentityIssued(
        **WorkerIdentityRead.model_validate(record).model_dump(), token=token
    )
