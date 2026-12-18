
from typing import Annotated
from uuid import UUID
import logging
from fastapi import Request
from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy.orm import Session

from app.modules.auth.models import UserSession, RefreshToken
from app.modules.users.models import User
from app.common.utils import normalize_name, utc_now
from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import AppException, UnauthorizedException
from app.modules.auth.models import UserSession
from app.modules.users.models import User

from datetime import timezone
logger = logging.getLogger("thermalai")
security = HTTPBearer(auto_error=False)

DEFAULT_TIMEZONE = "UTC"


def get_user_timezone(
    x_timezone: Annotated[str | None, Header()] = None,
) -> str:
    """
    Extract the user's timezone from the X-Timezone header.
    Defaults to UTC if not supplied.
    """
    return x_timezone or DEFAULT_TIMEZONE


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db: Session = Depends(get_db),
) -> User:

    if credentials is None or not credentials.credentials:
        raise AppException(
            message="Not authenticated. Please log in.",
            status_code=401,
        )

    token = credentials.credentials

    # STEP 1: Verify the JWT signature and read its claims.
    # Temporarily skip expiry validation so we can check the
    # database session before deciding whether refresh is allowed.
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            options={"verify_exp": False},
        )

        user_id = payload.get("user_id")
        session_id = payload.get("sid")

        if not user_id or not session_id:
            raise ValueError("Missing user_id or session_id")

        user_id = UUID(str(user_id))
        session_id = UUID(str(session_id))

    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise AppException(
            message="Invalid authentication token.",
            status_code=401,
        )

    # STEP 2: Check whether the user exists.
    user = (
        db.query(User)
        .filter(
            User.id == user_id,
            User.is_deleted.is_(False),
        )
        .first()
    )

    if not user:
        raise AppException(
            message="User not found or deleted.",
            status_code=401,
        )

    if not user.is_active:
        raise AppException(
            message="Your account is inactive. Please contact your administrator.",
            status_code=403,
        )
        
    # STEP 2.1: Validate the user's assigned role.
    # Reject authentication if the role does not exist
    # or has been deleted.

    from app.modules.roles.repository import RoleRepository

    role = RoleRepository(db).get_by_id(
        user.role_id
    )

    if role is None:
        logger.warning(
            (
                "AUTHENTICATION DENIED | "
                "reason=INVALID_OR_DELETED_ROLE | "
                "user_id=%s | "
                "role_id=%s"
            ),
            user.id,
            user.role_id,
        )

        raise AppException(
            message="Your assigned role is invalid or inactive. Please contact the administrator.",
            status_code=401,
        )

    # Delegated accounts cannot remain active when their creator is deactivated,
    # deleted or missing. This also protects endpoints missing explicit checks.
    if user.delegated_permissions_enabled:
        creator = db.get(User, user.created_by) if user.created_by else None
        from app.core.access import is_admin_child
        if (creator is None or not creator.is_active or creator.is_deleted
            or creator.delegated_permissions_enabled
            or not is_admin_child(db, creator)):
            raise AppException(message="Delegated access is no longer available", status_code=403)

    if user.delegated_permissions_enabled and role.name.strip().upper() in ("ADMIN", "SUPER_ADMIN"):
        raise AppException(message="Delegated accounts cannot use root administrator roles", status_code=403)

    # STEP 3: Validate this specific login session.
    user_session = (
        db.query(UserSession)
        .filter(
            UserSession.id == session_id,
            UserSession.user_id == user_id,
        )
        .first()
    )

    if not user_session:
        raise AppException(
            message="Session not found. Please log in again.",
            status_code=401,
        )

    if user_session.revoked or user_session.status != "ACTIVE":
        raise AppException(
            message="Your session is no longer active.",
            status_code=401,
        )

    # STEP 4: Check idle-session expiry BEFORE access-token expiry.
    now = utc_now()

    if now >= user_session.expires_at:
        from app.modules.auth.service import AuthService

        AuthService.expire_session(db, user_session, now)
        db.commit()

        raise AppException(
            message="Session expired due to inactivity. Please log in again.",
            status_code=401,
        )

    # STEP 5: The session is still ACTIVE.
    # Now check access-token expiry.
    try:
        jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )

    except jwt.ExpiredSignatureError:
        raise AppException(
            message="Access token expired",
            status_code=401,
        )

    except jwt.InvalidTokenError:
        raise AppException(
            message="Invalid authentication token.",
            status_code=401,
        )

    # AUDITOR has an immutable read-only guarantee, including endpoints that
    # have not yet been migrated to permission-specific dependencies.
    from app.core.access import _get_user_role_name
    if _get_user_role_name(db, user) == "AUDITOR" and request.method not in ("GET", "HEAD", "OPTIONS"):
        raise AppException(message="Auditor role is read-only", status_code=403)
    return user


def require_admin(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """
    Allow only active, non-delegated root ADMIN users.
    """

    from app.core.access import is_root_admin

    if not is_root_admin(db, current_user):
        raise UnauthorizedException()

    return current_user

def require_admin_family(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    from app.core.access import is_admin_family
    if not is_admin_family(db, current_user):
        raise UnauthorizedException()
    return current_user


def require_permission(permission_name: str):
    """
    Check whether the authenticated user has the requested permission.

    If access is denied:
    - Log the unauthorized attempt.
    - Return HTTP 403.
    """

    def checker(
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:

        from app.core.access import has_permission

        # Check the required permission.
        if not has_permission(
            db,
            current_user,
            permission_name,
        ):

            # Get the request trace ID.
            trace_id = getattr(
                request.state,
                "trace_id",
                None,
            )

            # Log the authorization failure.
            logger.warning(
                (
                    "ACCESS DENIED | "
                    "user_id=%s | "
                    "role_id=%s | "
                    "client_id=%s | "
                    "permission=%s | "
                    "method=%s | "
                    "path=%s | "
                    "trace_id=%s"
                ),
                current_user.id,
                current_user.role_id,
                current_user.client_id,
                permission_name,
                request.method,
                request.url.path,
                trace_id,
            )

            # Reject the request.
            raise UnauthorizedException()

        return current_user

    return checker
