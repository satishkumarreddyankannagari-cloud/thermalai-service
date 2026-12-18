from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission, require_admin
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.roles.schemas import (
    RoleCreate,
    RoleDropDownResponse,
    RoleResponse,
    RoleUpdate,
)
from app.modules.roles.service import RoleService
from app.modules.users.models import User


def get_role_service(db: Session = Depends(get_db)) -> RoleService:
    return RoleService(
        db=db,
        audit_service=ApplicationLogService(db),
    )


router = APIRouter(prefix="/api/roles", tags=["Roles"])


@router.post(
    "",
    response_model=RoleResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_role(
    role_data: RoleCreate,
    current_user: User = Depends(require_permission("ROLES_CREATE")),
    platform_admin: User = Depends(require_admin),
    service: RoleService = Depends(get_role_service),
) -> RoleResponse:
    return service.create_role(
        name=role_data.name,
        description=role_data.description,
        parent_id=role_data.parent_id,
        current_user=current_user,
    )


@router.get("", response_model=list[RoleResponse])
def get_roles(
    current_user: User = Depends(require_permission("ROLES_VIEW")),
    service: RoleService = Depends(get_role_service),
) -> list[RoleResponse]:
    return service.get_roles()


@router.get("/options", response_model=list[RoleDropDownResponse])
def list_roles_dropdown(
    current_user: User = Depends(require_permission("ROLES_OPTIONS_LIST_VIEW")),
    service: RoleService = Depends(get_role_service),
) -> list[RoleDropDownResponse]:
    return service.get_all_roles()


@router.get("/{role_id}", response_model=RoleResponse)
def get_role(
    role_id: UUID,
    current_user: User = Depends(require_permission("ROLES_DETAILS_VIEW")),
    service: RoleService = Depends(get_role_service),
) -> RoleResponse:
    return service.get_role(role_id)


@router.put("/{role_id}", response_model=RoleResponse)
def update_role(
    role_id: UUID,
    role_data: RoleUpdate,
    current_user: User = Depends(require_permission("ROLES_UPDATE")),
    platform_admin: User = Depends(require_admin),
    service: RoleService = Depends(get_role_service),
) -> RoleResponse:
    return service.update_role(
        role_id=role_id,
        name=role_data.name,
        description=role_data.description,
        parent_id=role_data.parent_id,
        parent_supplied="parent_id" in role_data.model_fields_set,
        current_user=current_user,
    )


@router.delete("/{role_id}", response_model=RoleResponse)
def delete_role(
    role_id: UUID,
    current_user: User = Depends(require_permission("ROLES_DELETE")),
    platform_admin: User = Depends(require_admin),
    service: RoleService = Depends(get_role_service),
) -> RoleResponse:
    return service.delete_role(
        role_id=role_id,
        current_user=current_user,
    )
