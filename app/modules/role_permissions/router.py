from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_admin, require_permission
from app.modules.role_permissions.schemas import (
    RolePermissionCreate,
    RolePermissionResponse,
)
from app.modules.role_permissions.service import RolePermissionService
from app.modules.users.models import User


router = APIRouter(
    prefix="/api/roles",
    tags=["Role Permissions"],
)


@router.post(
    "/{role_id}/permissions",
    response_model=RolePermissionResponse,
    status_code=status.HTTP_201_CREATED,
)
def assign_permissions(
    role_id: UUID,
    data: RolePermissionCreate,
    current_user: User = Depends(require_permission("ROLES_PERMISSIONS_CREATE")),      
    platform_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    mappings = RolePermissionService.assign_permissions(
        db=db,
        role_id=role_id,
        permission_ids=data.permission_ids,
        assign_to_all_sub_roles=data.assign_to_all_sub_roles,
        current_user=current_user,                     # ← pass it
    )

    return RolePermissionResponse(
        role_id=role_id,
        permission_ids=[
            mapping.permission_id
            for mapping in mappings
        ],
    )


@router.get(
    "/{role_id}/permissions",
    response_model=RolePermissionResponse,
    dependencies=[Depends(require_permission("ROLES_PERMISSIONS_VIEW"))],
)
def get_role_permissions(
    role_id: UUID,
    db: Session = Depends(get_db),
):
    permissions = RolePermissionService.get_role_permissions(
        db=db,
        role_id=role_id,
    )

    return RolePermissionResponse(
        role_id=role_id,
        permission_ids=[
            permission.id
            for permission in permissions
        ],
    )


@router.delete(
    "/{role_id}/permissions/{permission_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)

def remove_permission(
    role_id: UUID,
    permission_id: UUID,
    current_user: User = Depends(
        require_permission("ROLES_PERMISSIONS_DELETE")
    ),
    platform_admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    RolePermissionService.remove_permission(
        db=db,
        role_id=role_id,
        permission_id=permission_id,
        current_user=current_user,                     
    )

    return None