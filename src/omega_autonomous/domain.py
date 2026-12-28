import re
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ObjectiveStatus(StrEnum):
    QUEUED = "queued"
    PLANNED = "planned"
    EXECUTING = "executing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ObjectiveCreate(BaseModel):
    description: str = Field(min_length=5, max_length=4000)
    requested_by: str = Field(default="api", min_length=1, max_length=200)


class ObjectiveRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    description: str
    requested_by: str
    status: ObjectiveStatus
    created_at: datetime


class TaskCreate(BaseModel):
    task_type: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,99}$")
    payload: dict
    max_attempts: int = Field(default=5, ge=1, le=20)
    deadline_at: datetime | None = None


class TaskRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    task_type: str
    status: str
    result: dict | None
    attempt_count: int
    max_attempts: int
    available_at: datetime
    deadline_at: datetime | None
    cancellation_requested_at: datetime | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class WorkerIdentityCreate(BaseModel):
    worker_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")
    allowed_task_types: list[str] = Field(min_length=1, max_length=100)
    max_concurrency: int = Field(default=1, ge=1, le=32, strict=True)

    @field_validator("allowed_task_types")
    @classmethod
    def validate_allowed_task_types(cls, values: list[str]) -> list[str]:
        pattern = re.compile(r"^[a-z][a-z0-9_.-]{0,99}$")
        if len(set(values)) != len(values) or any(
            not pattern.fullmatch(item) for item in values
        ):
            raise ValueError(
                "allowed_task_types must be unique valid task type identifiers"
            )
        return values


class WorkerIdentityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    worker_id: str
    allowed_task_types: list[str]
    max_concurrency: int
    created_by: str
    created_at: datetime
    last_authenticated_at: datetime | None
    revoked_at: datetime | None


class WorkerIdentityIssued(WorkerIdentityRead):
    token: str
