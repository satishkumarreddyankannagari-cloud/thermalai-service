from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class RoleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(..., min_length=1, max_length=255)
    parent_id: UUID | None = None


class RoleUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(..., min_length=1, max_length=255)
    parent_id: UUID | None = None


class RoleResponse(BaseModel):
    id: UUID
    name: str
    description: str | None
    parent_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
    is_deleted: bool
    deleted_at: datetime | None

    model_config = {"from_attributes": True}


class RoleDropDownResponse(BaseModel):
    id: UUID
    name: str
    parent_id: UUID | None = None

    model_config = {"from_attributes": True}
