from uuid import UUID

from fastapi import APIRouter, Depends, status, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_admin, require_permission
from app.modules.permissions.schemas import (
    PermissionCreate,
    PermissionModulesResponse,
    PermissionResponse,
    PermissionUpdate,
)
from app.modules.permissions.service import PermissionService
from app.modules.users.models import User


router = APIRouter(
    prefix="/api/permissions",
    tags=["Permissions"],
)


@router.post(
    "",
    response_model=PermissionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_permission(
    data: PermissionCreate,
    current_user: User = Depends(require_permission("PERMISSIONS_CREATE")),
    db: Session = Depends(get_db),
):
    return PermissionService.create_permission(
        db=db,
        data=data,
        current_user=current_user,
    )


@router.get(
    "",
    response_model=list[PermissionResponse],
    dependencies=[Depends(require_permission("PERMISSIONS_VIEW"))],
)
def get_permissions(
    db: Session = Depends(get_db),
    search: str | None = Query(
        default=None,
        description="Search permissions by name or description",
    ),
):
    return PermissionService.get_permissions(
        db=db,
        search=search,
    )


@router.get(
    "/modules",
    response_model=PermissionModulesResponse,
    dependencies=[Depends(require_permission("PERMISSIONS_VIEW"))],
)
def get_permission_modules(
    db: Session = Depends(get_db),
    search: str | None = Query(
        default=None,
        description="Search permissions by name or description",
    ),
):
    return PermissionService.get_permission_modules(
        db=db,
        search=search,
    )


@router.get(
    "/{permission_id}",
    response_model=PermissionResponse,
    dependencies=[Depends(require_permission("PERMISSIONS_DETAILS_VIEW"))],
)
def get_permission(
    permission_id: UUID,
    db: Session = Depends(get_db),
):
    return PermissionService.get_permission(
        db=db,
        permission_id=permission_id,
    )


@router.put(
    "/{permission_id}",
    response_model=PermissionResponse,
)
def update_permission(
    permission_id: UUID,
    data: PermissionUpdate,
    current_user: User = Depends(require_permission("PERMISSIONS_UPDATE")),
    db: Session = Depends(get_db),
):
    return PermissionService.update_permission(
        db=db,
        permission_id=permission_id,
        data=data,
        current_user=current_user,
    )


@router.delete(
    "/{permission_id}",
    response_model=PermissionResponse,
)
def delete_permission(
    permission_id: UUID,
    current_user: User = Depends(require_permission("PERMISSIONS_DELETE")),     
    db: Session = Depends(get_db),
):
    return PermissionService.delete_permission(
        db=db,
        permission_id=permission_id,
        current_user=current_user,                   
    )
