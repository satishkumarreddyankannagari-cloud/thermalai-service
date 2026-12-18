from uuid import UUID

from pydantic import BaseModel, Field


class RolePermissionCreate(BaseModel):
    permission_ids: list[UUID] = Field(..., min_length=1)
    assign_to_all_sub_roles: bool = False


class RolePermissionResponse(BaseModel):
    role_id: UUID
    permission_ids: list[UUID]
