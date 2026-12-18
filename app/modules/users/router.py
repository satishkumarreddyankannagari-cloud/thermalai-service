from fastapi import APIRouter, Depends, status, Query
from sqlalchemy.orm import Session
from uuid import UUID
from app.core.database import get_db
from app.core.dependencies import get_current_user, require_permission
from app.modules.users.models import User
from app.modules.users.schemas import (
    DeleteUserResponse,
    UserCreate,
    UserEntitlementsResponse,
    UserResponse,
    UserUpdate,
    UserMutationResponse,
    UserStatusUpdate,
    PaginatedUsersResponse,
)
from app.modules.users.service import UserService

def get_user_service(
    db: Session = Depends(get_db),
) -> UserService:
    return UserService(db)

router = APIRouter(prefix="/api/users",tags=["Users"],)

@router.get("/entitlements",response_model=UserEntitlementsResponse,)
def get_user_entitlements(
    current_user: User = Depends(get_current_user),
    service: UserService = Depends(get_user_service),
):
    return service.get_entitlements(current_user)

@router.get("/delegation-options")
def get_delegation_options(
    current_user: User = Depends(require_permission("USERS_CREATE")),
    service: UserService = Depends(get_user_service),
):
    return service.get_delegation_options(current_user)

@router.post(
    "",
    response_model=UserMutationResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("USERS_CREATE"))],
)
def create_user(
    user_data: UserCreate,
    current_user: User = Depends(
        require_permission("USERS_CREATE")
    ),
    service: UserService = Depends(get_user_service),
):
    user = service.create_user(
        user_data=user_data,
        current_user=current_user,
    )

    return UserMutationResponse(
        id=user.id,
        message="User created successfully.",
    )
@router.get(
    "",
    response_model=PaginatedUsersResponse,
)
def get_users(
    search: str | None = Query(default=None, min_length=1),
    role_id: UUID | None = Query(default=None),
    client_id: UUID | None = Query(default=None),
    site_id: UUID | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    view: str = Query(
        default="users",
        pattern="^(users|deactivated)$",
    ),
    current_user: User = Depends(require_permission("USERS_VIEW")),
    service: UserService = Depends(get_user_service),
    role_parent_id: UUID | None = Query(default=None),
):
    return service.get_users(
        current_user=current_user,
        role_parent_id=role_parent_id,
        search=search,
        role_id=role_id,
        client_id=client_id,
        site_id=site_id,
        view=view,
        page=page,
        page_size=page_size,
    )
@router.get(
    "/search",
    response_model=PaginatedUsersResponse,
)
def search_users(
    search: str = Query(..., min_length=1),
    view: str = Query(
        default="users",
        pattern="^(users|deactivated)$",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    current_user: User = Depends(require_permission("USERS_SEARCH_LIST_VIEW")),
    service: UserService = Depends(get_user_service),
):
    return service.search_users(
        search=search,
        current_user=current_user,
        view=view,
        page=page,
        page_size=page_size,
    )
@router.get(
    "/count",
)
def count_users(
    current_user: User = Depends(
        require_permission("USERS_COUNT_LIST_VIEW")
    ),
    service: UserService = Depends(get_user_service),
):
    return service.count_users(
        current_user=current_user
    )

@router.get("/verified-site-engineers")
def get_verified_site_engineers(
    current_user: User = Depends(
        require_permission("TICKETS_ASSIGN")
    ),
    service: UserService = Depends(get_user_service),
):
    return service.get_verified_site_engineers()

@router.get("/{user_id}",response_model=UserResponse,)
def get_user(
    user_id: UUID,
    current_user: User = Depends(require_permission("USERS_DETAILS_VIEW")),
    service: UserService = Depends(get_user_service),
):
    return service.get_user(id=user_id,current_user=current_user,)

@router.put(
    "/{user_id}",
    response_model=UserMutationResponse,
)
def update_user(
    user_id: UUID,
    user_data: UserUpdate,
    current_user: User = Depends(
        require_permission("USERS_UPDATE")
    ),
    service: UserService = Depends(get_user_service),
):
    user = service.update_user(
        id=user_id,
        user_data=user_data,
        current_user=current_user,
    )

    return UserMutationResponse(
        id=user.id,
        message="User updated successfully.",
    )

@router.delete(
    "/{user_id}",
    response_model=DeleteUserResponse,
)
def delete_user(
    user_id: UUID,
    current_user: User = Depends(
        require_permission("USERS_DELETE")
    ),
    service: UserService = Depends(get_user_service),
):
    service.delete_user(
        user_id=user_id,
        current_user=current_user,
    )
    return {"message": "User deleted successfully."}

@router.post(
    "/{user_id}/resend-invitation",
    response_model=UserMutationResponse,
)
def resend_invitation(
    user_id: UUID,
    current_user: User = Depends(
        require_permission("USERS_RESEND_INVITATION_CREATE")
    ),
    service: UserService = Depends(get_user_service),
):
    target = service.user_repository.get_by_id(user_id)
    if target is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="User not found")
    service._assert_manage_user(target, current_user)
    service.resend_invitation(user_id)

    return UserMutationResponse(
        id=user_id,
        message="Invitation requested successfully. The recipient should receive an email shortly.",
    )
@router.patch(
    "/{user_id}/status",
    response_model=UserMutationResponse,
)
def update_user_status(
    user_id: UUID,
    data: UserStatusUpdate,
    current_user: User = Depends(
        require_permission("USERS_STATUS_PATCH")
    ),
    service: UserService = Depends(get_user_service),
):
    user = service.update_user_status(
        user_id=user_id,
        is_active=data.is_active,
        current_user=current_user,
    )

    return UserMutationResponse(
        id=user.id,
        message=(
            "User activated successfully."
            if user.is_active
            else "User deactivated successfully."
        ),
    )