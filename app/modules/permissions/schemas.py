from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PermissionCreate(BaseModel):
    name: str = Field(
        ...,
        min_length=1,
        max_length=100,
    )
    description: str | None = Field(
        default=None,
        max_length=255,
    )


class PermissionUpdate(BaseModel):
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )
    description: str | None = Field(
        default=None,
        max_length=255,
    )


class PermissionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    created_at: datetime
    updated_at: datetime | None
    is_deleted: bool
    deleted_at: datetime | None


class PermissionCatalogItem(BaseModel):
    id: UUID
    name: str
    label: str
    description: str | None
    module_key: str
    module_label: str
    method: str
    action: str
    endpoint: str


class PermissionModuleResponse(BaseModel):
    key: str
    label: str
    permissions: list[PermissionCatalogItem]


class PermissionModulesResponse(BaseModel):
    modules: list[PermissionModuleResponse]
