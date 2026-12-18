
from typing import Optional
from uuid import UUID
from app.modules.auth.schemas import (
    AcceptInvitationRequest,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    VerifyResetOTPRequest,
)
from fastapi import APIRouter, Cookie, Depends, Response, Request
from fastapi.security import HTTPAuthorizationCredentials
import jwt
from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user, security
from app.core.exceptions import AppException
from app.core.security import create_access_token
from app.modules.auth.models import UserSession
from app.modules.auth.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
)
from app.modules.auth.service import AuthService, _client_info
from app.modules.users.models import User



router = APIRouter(
    prefix="/api/auth",
    tags=["Authentication"],
)


# ── Cookie helpers ─────────────────────────────────────────────────────────

REFRESH_COOKIE_NAME = "refresh_token"

_REFRESH_MAX_AGE = (
    settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60
)


def _set_refresh_cookie(
    response: Response,
    raw_token: str,
) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=raw_token,
        max_age=_REFRESH_MAX_AGE,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        path="/api/auth",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path="/api/auth",
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
    )


# ── Session helper ─────────────────────────────────────────────────────────

def _get_session_id(
    credentials: HTTPAuthorizationCredentials,
) -> UUID:
    """Extract the session ID from an authenticated JWT."""

    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )

        session_id = payload.get("sid")

        if not session_id:
            raise ValueError("Missing session ID")

        return UUID(str(session_id))

    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise AppException(
            message="Invalid authentication session.",
            status_code=401,
        )



# ── Login ──────────────────────────────────────────────────────────────────

@router.post(
    "/login",
    response_model=LoginResponse,
)
def login(
    data: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """
    Authenticate user and create a new session.

    Returns an access token and sets an HttpOnly refresh token cookie.
    """

    user, raw_refresh_token, session_id = AuthService.login_with_audit(
        db=db,
        email=data.email,
        password=data.password,
        client_info=_client_info(request),
    )

    user_session = (
        db.query(UserSession)
        .filter(
            UserSession.id == session_id,
            UserSession.user_id == user.id,
        )
        .first()
    )

    if not user_session:
        raise AppException(
            message="Unable to create login session.",
            status_code=500,
        )

    access_token = create_access_token(
        user_id=user.id,
        session_id=session_id,
        expires_at=user_session.access_token_expires_at,
    )

    _set_refresh_cookie(
        response,
        raw_refresh_token,
    )

    return LoginResponse(
        access_token=access_token,
        token_type="bearer",
    )


@router.post("/accept-invitation")
def accept_invitation(
    data: AcceptInvitationRequest,
    db: Session = Depends(get_db),
):
    AuthService.accept_invitation(
        db=db,
        token=data.token,
        new_password=data.new_password,
    )

    return {
        "success": True,
        "message": "Your account has been activated successfully. You can now log in.",
    }


@router.post("/forgot-password")
def forgot_password(
    data: ForgotPasswordRequest,
    db: Session = Depends(get_db),
):
    AuthService.request_password_reset(
        db=db,
        email=str(data.email),
    )

    return {
        "success": True,
        "message": "Password reset requested. Check your email shortly for the verification code.",
    }


@router.post("/verify-reset-otp")
def verify_reset_otp(
    data: VerifyResetOTPRequest,
    db: Session = Depends(get_db),
):
    reset_token = AuthService.verify_reset_otp(
        db=db,
        email=str(data.email),
        otp=data.otp,
    )

    return {
        "success": True,
        "reset_token": reset_token,
        "message": "OTP verified successfully. You can now reset your password.",
    }


@router.post("/reset-password")
def reset_password(
    data: ResetPasswordRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    AuthService.reset_password(
        db=db,
        token=data.reset_token,
        new_password=data.new_password,
    )

    # Clear the current browser's refresh token cookie.
    _clear_refresh_cookie(response)

    return {
        "success": True,
        "message": "Your password has been reset successfully. Please log in again.",
    }


# ── Refresh token ──────────────────────────────────────────────────────────

@router.post(
    "/refresh",
    response_model=LoginResponse,
)
def refresh_token(
    response: Response,
    db: Session = Depends(get_db),
    refresh_token: Optional[str] = Cookie(
        default=None,
        alias=REFRESH_COOKIE_NAME,
    ),
):
    """
    Rotate refresh token after validating the associated session.

    Inactivity timeout is enforced by AuthService.
    """

    if not refresh_token:
        raise AppException(
            message="No refresh token provided. Please log in again.",
            status_code=401,
        )

    user, new_raw_refresh, session_id = (
        AuthService.rotate_refresh_token(
            db=db,
            raw_token=refresh_token,
        )
    )

    user_session = (
        db.query(UserSession)
        .filter(
            UserSession.id == session_id,
            UserSession.user_id == user.id,
            UserSession.status == "ACTIVE",
        )
        .first()
    )

    if not user_session:
        raise AppException(
            message="Session is no longer active.",
            status_code=401,
        )

    new_access_token = create_access_token(
        user_id=user.id,
        session_id=session_id,
        expires_at=user_session.access_token_expires_at,
    )

    _set_refresh_cookie(
        response,
        new_raw_refresh,
    )

    return LoginResponse(
        access_token=new_access_token,
        token_type="bearer",
    )


# ── Get current session ────────────────────────────────────────────────────

@router.get("/session")
def get_session(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):

    session_id = _get_session_id(credentials)

    user_session = (
        db.query(UserSession)
        .filter(
            UserSession.id == session_id,
            UserSession.user_id == current_user.id,
            UserSession.status == "ACTIVE",
            UserSession.revoked.is_(False),
        )
        .first()
    )

    if not user_session:
        raise AppException(
            message="Session not found or expired.",
            status_code=401,
        )

    now = utc_now()

    remaining_seconds = max(
        0,
        int(
            (user_session.expires_at - now).total_seconds()
        ),
    )

    if remaining_seconds <= 0:
        AuthService.expire_session(db, user_session, now)
        db.commit()

        raise AppException(
            message="Session expired due to inactivity. Please log in again.",
            status_code=401,
        )

    return {
        "success": True,
        "session_id": str(user_session.id),
        "status": user_session.status,
        "is_active": True,

        "login_time": user_session.created_at,
        "last_activity_at": user_session.last_activity_at,
        "last_refresh_at": user_session.last_refresh_at,

        "access_token_expires_at": (
            user_session.access_token_expires_at
        ),

        "expires_at": user_session.expires_at,
        "remaining_seconds": remaining_seconds,

        "idle_timeout_minutes": settings.IDLE_SESSION_TIMEOUT_MINUTES,
        "warning_before_expiry_minutes": (
            settings.SESSION_EXPIRY_WARNING_MINUTES
        ),
    }


# ── Record user activity ───────────────────────────────────────────────────

@router.post("/activity")
def record_activity(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):

    session_id = _get_session_id(credentials)

    user_session = (
        db.query(UserSession)
        .filter(
            UserSession.id == session_id,
            UserSession.user_id == current_user.id,
        )
        .with_for_update()
        .first()
    )

    if (
        not user_session
        or user_session.revoked
        or user_session.status != "ACTIVE"
    ):
        raise AppException(
            message="Session is no longer active.",
            status_code=401,
        )

    now = utc_now()

    # Never revive an expired session.
    if now >= user_session.expires_at:
        AuthService.expire_session(db, user_session, now)
        db.commit()

        raise AppException(
            message="Session expired due to inactivity. Please log in again.",
            status_code=401,
        )

    # Genuine user activity extends ONLY this session.
    idle_timeout_minutes = AuthService.extend_session(
        db, user_session, now
    )

    db.commit()
    db.refresh(user_session)

    return {
        "success": True,
        "status": user_session.status,
        "session_id": str(user_session.id),
        "message": "Session activity updated successfully.",

        "last_activity_at": user_session.last_activity_at,
        "last_refresh_at": user_session.last_refresh_at,

        "access_token_expires_at": (
            user_session.access_token_expires_at
        ),

        "expires_at": user_session.expires_at,

        "idle_timeout_minutes": idle_timeout_minutes,
    }


# ── Logout ─────────────────────────────────────────────────────────────────

@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    refresh_token: Optional[str] = Cookie(
        default=None,
        alias=REFRESH_COOKIE_NAME,
    ),
):
    """
    Revoke the associated session and refresh tokens.
    Clear the refresh token cookie.
    """

    if refresh_token:
        AuthService.logout_with_audit(
            db=db,
            raw_token=refresh_token,
            client_info=_client_info(request),
        )

    _clear_refresh_cookie(response)

    return {
        "success": True,
        "message": "Logged out successfully.",
    }


# ── Change password ────────────────────────────────────────────────────────

@router.put("/change-password")
def change_password(
    data: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Change the authenticated user's password.
    """

    AuthService.change_password(
        db=db,
        user=current_user,
        old_password=data.old_password,
        new_password=data.new_password,
        confirm_password=data.confirm_password,
    )

    return {
        "success": True,
        "message": "Password changed successfully.",
    }
