from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ObjectiveStatus(StrEnum):
    QUEUED = "queued"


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
