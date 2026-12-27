from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class ObjectiveStatus(StrEnum):
    QUEUED = "queued"


class ObjectiveCreate(BaseModel):
    description: str = Field(min_length=5, max_length=4000)
    requested_by: str = Field(default="api", min_length=1, max_length=200)


class Objective(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    description: str
    requested_by: str
    status: ObjectiveStatus = ObjectiveStatus.QUEUED
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
