from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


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
