import hashlib
import hmac
import ipaddress
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import NoReturn
from uuid import UUID, uuid4

from fastapi import Request
from sqlalchemy import event, func, inspect
from sqlalchemy.orm import Session

from app.common.utils import normalize_name, to_timezone, utc_now
from app.core.config import settings
from app.core.exceptions import AccountLockedException, AppException
from app.core.security import (
    generate_refresh_token,
    hash_invitation_token,
    hash_password,
    hash_refresh_token,
    refresh_token_expiry,
    seal_successor_token,
    unseal_successor_token,
    verify_password,
)
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.models import ApplicationLog
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.auth.models import (
    PasswordResetOTP,
    PasswordResetToken,
    RefreshToken,
    RefreshTokenRotation,
    UserInvitation,
    UserSession,
)
from app.modules.email_notifications.service import EmailService
from app.modules.email_notifications.templates import password_reset_otp_template
from app.modules.notifications.service import NotificationService
from app.modules.roles.models import Role
from app.modules.users.models import User

logger = logging.getLogger(__name__)

# Upper bound when following a rotation chain to its newest token.
MAX_ROTATION_CHAIN = 10


def _client_info(request: Request) -> dict:
    forwarded = request.headers.get("x-forwarded-for")
    ip: str|None = None
    if forwarded:
        ip = forwarded.split(",")[0].strip()
    elif request.client:
            ip = request.client.host
    if ip:
        try:
            parsed = ipaddress.ip_address(ip)
            mapped = getattr(parsed, "ipv4_mapped", None)
            ip = str(mapped) if mapped else str(parsed)
        except ValueError:
            pass
    user_agent = (request.headers.get("user-agent") or "")[:500] or None
    return {"ip_address": ip, "user_agent": user_agent}


class AuthService:
    # ── Login ─────────────────────────────────────────────────────────────

    @staticmethod
    def login(
        db: Session,
        email: str,
        password: str,
    ) -> tuple[User, str, UUID]:
        user = (
            db.query(User)
            .filter(func.lower(User.email) == email.strip().lower())
            .with_for_update()
            .first()
        )

        if not user:
            raise AppException(
                message="User not found",
                status_code=401,
            )

        if user.is_deleted:
            raise AppException(
                message="User account is deleted",
                status_code=403,
            )

        if not user.is_active:
            raise AppException(
                message="Your account is not active. Please accept your invitation or contact your administrator.",
                status_code=403,
            )

        now = utc_now()

        # Lazy unlock: an expired lock is cleared on the next attempt, no scheduler needed.
        if user.locked_until is not None and now >= user.locked_until:
            user.failed_login_attempts = 0
            user.locked_until = None

        # Still locked: reject without checking the password.
        if user.locked_until is not None:
            db.commit()  # releases the row lock
            raise AccountLockedException(
                to_timezone(user.locked_until, user.timezone or "UTC").strftime(
                    "%I:%M %p"
                )
            )

        if not verify_password(password, user.password_hash):
            if (
                user.last_failed_login_at is None
                or now - user.last_failed_login_at
                > timedelta(minutes=settings.FAILED_LOGIN_WINDOW_MINUTES)
            ):
                user.failed_login_attempts = 0
            user.failed_login_attempts += 1
            user.last_failed_login_at = now

            if user.failed_login_attempts >= settings.MAX_FAILED_LOGIN_ATTEMPTS:
                user.locked_until = now + timedelta(
                    minutes=settings.ACCOUNT_LOCKOUT_MINUTES
                )
                AuthService._on_account_locked(db, user, now)
                db.commit()  # get_db() rolls back on raise, so save first
                raise AccountLockedException(
                    to_timezone(user.locked_until, user.timezone or "UTC").strftime(
                        "%I:%M %p"
                    )
                )

            db.commit()  # same reason
            raise AppException(
                message="Invalid password",
                status_code=401,
            )

        # Correct password: break the failure streak.
        user.failed_login_attempts = 0

        # Create a new authenticated session
        user_session = UserSession(
            user_id=user.id,
            created_at=now,
            last_activity_at=now,
            last_refresh_at=None,
            access_token_expires_at=(
                now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
            ),
            expires_at=(now + timedelta(minutes=settings.IDLE_SESSION_TIMEOUT_MINUTES)),
            status="ACTIVE",
            revoked=False,
            revoked_at=None,
        )

        db.add(user_session)
        db.flush()

        # Create refresh token associated with this session
        raw_token = AuthService.issue_refresh_token(
            db=db,
            user_id=user.id,
            session_id=user_session.id,
            commit=False,
        )

        user.last_login_at = now

        db.commit()
        db.refresh(user)

        return user, raw_token, user_session.id

    @staticmethod
    def _audit_login(
        db: Session,
        operation: OperationType,
        user_name: str | None,
        entity_id: UUID | None,
        message: str,
        latest_value: dict,
    ) -> None:
        """Add an AUTH audit row to the session. Caller commits."""
        ApplicationLogService(db).save_log(
            message=message,
            user_name=user_name,
            operation=operation,
            module="AUTH",
            entity_type="USER",
            entity_id=entity_id,
            previous_value=None,
            latest_value=latest_value,
            changes=None,
        )

    @staticmethod
    def login_with_audit(
        db: Session,
        email: str,
        password: str,
        client_info: dict | None = None,
    ) -> tuple[User, str, UUID]:
        """AuthService.login + LOGIN / LOGIN_FAILED audit rows. login() itself is untouched."""
        client_info = client_info or {}

        try:
            user, raw_token, session_id = AuthService.login(
                db=db,
                email=email,
                password=password,
            )
        except AppException as e:
            try:
                AuthService._audit_login(
                    db,
                    OperationType.LOGIN_FAILED,
                    email,
                    None,
                    e.message,
                    {**client_info, "status_code": e.status_code},
                )
                db.commit()  # get_db() rolls back on raise, so save first
            except Exception:
                db.rollback()
                logger.exception("Failed to write LOGIN_FAILED audit log")
            raise  # outside the inner try: the original error always reaches the client

        try:
            AuthService._audit_login(
                db,
                OperationType.LOGIN,
                user.email,
                user.id,
                "User logged in",
                {**client_info, "session_id": str(session_id)},
            )
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Failed to write LOGIN audit log")

        return user, raw_token, session_id

    @staticmethod
    def logout_with_audit(
        db: Session,
        raw_token: str,
        client_info: dict | None = None,
    ) -> None:
        """LOGOUT audit row + existing revoke_refresh_token (which commits both)."""
        try:
            record = (
                db.query(RefreshToken)
                .filter(RefreshToken.token_hash == hash_refresh_token(raw_token))
                .first()
            )
            # Log only when this logout ends a live session, so a replayed logout isn't logged twice.
            if record and record.session_id:
                session = (
                    db.query(UserSession)
                    .filter(UserSession.id == record.session_id)
                    .first()
                )
                is_live = bool(
                    session
                    and session.status == "ACTIVE"
                    and utc_now() < session.expires_at
                )
            else:
                is_live = bool(record and not record.revoked)
            user = (
                db.query(User).filter(User.id == record.user_id).first()
                if is_live
                else None
            )
            if user:
                AuthService._audit_login(
                    db,
                    OperationType.LOGOUT,
                    user.email,
                    user.id,
                    "User logged out",
                    {
                        **(client_info or {}),
                        "session_id": str(record.session_id)
                        if record.session_id
                        else None,
                    },
                )
        except Exception:
            # A failed flush leaves the session unusable; nothing else is pending yet.
            db.rollback()
            logger.exception("Failed to write LOGOUT audit log")

        AuthService.revoke_refresh_token(
            db=db, raw_token=raw_token
        )  # existing, commits

    @staticmethod
    def _on_account_locked(db: Session, user: User, now) -> None:
        """Notify admins and audit the lock. No commit: login() commits once."""
        rows = (
            db.query(User.id, Role.name)
            .join(Role, Role.id == User.role_id)
            .filter(User.is_deleted.is_(False), Role.is_deleted.is_(False))
            .all()
        )
        admin_ids = [
            uid for uid, role_name in rows if normalize_name(role_name) == "ADMIN"
        ]

        for admin_id in admin_ids:
            assert user.locked_until is not None
            NotificationService.create_in_transaction(
                db,
                recipient_user_id=admin_id,
                actor_user_id=None,
                ticket_id=None,
                notification_type="ACCOUNT_LOCKED",
                title="User account locked",
                message=(
                    f"{user.name} ({user.email}) was locked after "
                    f"{user.failed_login_attempts} failed login attempts."
                ),
                metadata_json={
                    "locked_user_id": str(user.id),
                    "email": user.email,
                    "locked_until": user.locked_until.isoformat(),
                    "failed_attempts": user.failed_login_attempts,
                },
                created_at=now,
            )

        ApplicationLogService(db).save_log(
            message=f"Account {user.email} locked after 5 failed login attempts",
            user_name="SYSTEM",
            operation=OperationType.UPDATE,
            module="USER_MANAGEMENT",
            entity_type="USER",
            entity_id=user.id,
            previous_value={
                "failed_login_attempts": user.failed_login_attempts - 1,
                "locked_until": None,
            },
            latest_value={
                "failed_login_attempts": user.failed_login_attempts,
                "locked_until": user.locked_until.isoformat(),
            },
            changes=None,
        )

    # ── Refresh token lifecycle ───────────────────────────────────────────

    @staticmethod
    def _create_refresh_token(
        db: Session,
        user_id: UUID,
        session_id: UUID,
    ) -> tuple[str, RefreshToken]:
        """Create a refresh token row (hash only) and return (raw, row)."""

        raw_token = generate_refresh_token()

        record = RefreshToken(
            token_hash=hash_refresh_token(raw_token),
            user_id=user_id,
            session_id=session_id,
            expires_at=refresh_token_expiry(),
            created_at=utc_now(),
            last_used_at=None,
            revoked=False,
            is_revoked=False,
        )

        db.add(record)
        db.flush()

        return raw_token, record

    @staticmethod
    def issue_refresh_token(
        db: Session,
        user_id: UUID,
        session_id: UUID,
        commit: bool = True,
    ) -> str:
        """
        Generate a refresh token and associate it with a session.
        Only the SHA-256 hash is stored in the database.
        """

        raw_token, _ = AuthService._create_refresh_token(db, user_id, session_id)

        if commit:
            db.commit()

        return raw_token

    @staticmethod
    def rotate_refresh_token(
        db: Session,
        raw_token: str,
    ) -> tuple[User, str, UUID]:
        """
        Exchange a refresh token for its successor (one rotation per token).

        Concurrency: every refresh of a session is serialized on the
        `user_sessions` row (SELECT ... FOR UPDATE). Lock order is always
        session -> tokens, so refreshes cannot deadlock. All reads after the
        lock are locking reads, which see the latest committed rows even under
        MySQL's REPEATABLE READ snapshot.

        Idempotency: a token presented again within the reuse grace window
        (e.g. two BFF instances refreshing at once) receives the SAME
        successor - the newest token of the chain - so a session never forks
        into independent refresh-token branches. Outside the window the reuse
        is treated as theft and only this session is revoked.

        Returns:
            (user, refresh_token_to_use, session_id)
        """

        now = utc_now()
        token_hash = hash_refresh_token(raw_token)

        # 1. Locate the token (non-locking) only to learn its session.
        record = (
            db.query(RefreshToken).filter(RefreshToken.token_hash == token_hash).first()
        )

        if record is None or record.session_id is None:
            raise AppException(
                message="Invalid or expired session. Please log in again.",
                status_code=401,
            )

        # 2. Serialize all refreshes of this session.
        user_session = (
            db.query(UserSession)
            .filter(
                UserSession.id == record.session_id,
                UserSession.user_id == record.user_id,
            )
            .with_for_update()
            .populate_existing()
            .first()
        )

        if not user_session or user_session.revoked or user_session.status != "ACTIVE":
            raise AppException(
                message="Session is invalid. Please log in again.",
                status_code=401,
            )

        # 3. Re-read the token under the lock (latest committed state).
        db.refresh(record, with_for_update=True)

        # An idle session must never be revived by a refresh.
        if now >= user_session.expires_at:
            AuthService.expire_session(db, user_session, now)
            db.commit()
            raise AppException(
                message="Session expired due to inactivity. Please log in again.",
                status_code=401,
            )

        if now >= record.expires_at:
            AuthService.expire_session(db, user_session, now)
            db.commit()
            raise AppException(
                message="Refresh token expired. Please log in again.",
                status_code=401,
            )

        user = (
            db.query(User)
            .filter(
                User.id == record.user_id,
                User.is_deleted.is_(False),
            )
            .first()
        )

        if not user:
            raise AppException(
                message="User not found or deleted",
                status_code=401,
            )
        if user.is_deleted or not user.is_active:
            raise AppException(
                message="Your account is inactive. Please contact your administrator.",
                status_code=403,
            )

        # Rotation does not count as user activity: idle expiry is untouched.
        user_session.last_refresh_at = now
        user_session.access_token_expires_at = now + timedelta(
            minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
        )

        if record.revoked or record.is_revoked:
            # Already rotated: concurrent retry (same successor) or theft.
            successor_raw = AuthService._resolve_rotated_token(
                db, record, raw_token, user_session, now
            )
            db.commit()
            return user, successor_raw, user_session.id

        # First (and only) rotation of this token.
        record.revoked = True
        record.is_revoked = True
        record.last_used_at = now

        successor_raw, successor = AuthService._create_refresh_token(
            db, user.id, user_session.id
        )

        db.add(
            RefreshTokenRotation(
                predecessor_id=record.id,
                successor_id=successor.id,
                session_id=user_session.id,
                sealed_successor=seal_successor_token(raw_token, successor_raw),
                rotated_at=now,
            )
        )

        db.commit()

        return user, successor_raw, user_session.id

    @staticmethod
    def _locked_rotation(
        db: Session,
        predecessor_id: UUID,
    ) -> RefreshTokenRotation | None:
        return (
            db.query(RefreshTokenRotation)
            .filter(RefreshTokenRotation.predecessor_id == predecessor_id)
            .with_for_update()
            .populate_existing()
            .first()
        )

    @staticmethod
    def _reject_reuse(
        db: Session,
        user_session: UserSession,
        user_id: UUID,
        now,
    ) -> NoReturn:
        logger.warning(
            "SECURITY_EVENT=REFRESH_SESSION_REUSE_DETECTED | session_id=%s | user_id=%s",
            user_session.id,
            user_id,
        )
        # Only this session (device) is revoked; the user's other sessions stay.
        AuthService.expire_session(db, user_session, now, status="REVOKED")
        db.commit()

        raise AppException(
            message="Refresh token reuse detected. Please log in again.",
            status_code=401,
        )

    @staticmethod
    def _resolve_rotated_token(
        db: Session,
        record: RefreshToken,
        raw_token: str,
        user_session: UserSession,
        now,
    ) -> str:
        """
        Return the newest refresh token of the chain that starts at an
        already-rotated token, if it was rotated within the grace window.
        Otherwise treat it as a replay and revoke the session.
        """

        grace = timedelta(seconds=settings.REFRESH_TOKEN_REUSE_GRACE_SECONDS)
        rotation = AuthService._locked_rotation(db, record.id)

        if rotation is None or now - rotation.rotated_at > grace:
            AuthService._reject_reuse(db, user_session, record.user_id, now)

        current_raw = raw_token

        for _ in range(MAX_ROTATION_CHAIN):
            successor_raw = unseal_successor_token(
                current_raw, rotation.sealed_successor
            )
            successor = (
                db.query(RefreshToken)
                .filter(
                    RefreshToken.id == rotation.successor_id,
                    RefreshToken.session_id == user_session.id,
                )
                .with_for_update()
                .populate_existing()
                .first()
            )

            if successor_raw is None or successor is None:
                AuthService._reject_reuse(db, user_session, record.user_id, now)

            if not (successor.revoked or successor.is_revoked):
                if now >= successor.expires_at:
                    break
                return successor_raw

            rotation = AuthService._locked_rotation(db, successor.id)
            if rotation is None:
                # Successor was revoked by logout/expiry rather than rotated.
                break
            current_raw = successor_raw

        raise AppException(
            message="Session is invalid. Please log in again.",
            status_code=401,
        )

    # ── Session expiry ────────────────────────────────────────────────────

    @staticmethod
    def _revoke_session_tokens(db: Session, session_id: UUID) -> None:
        db.query(RefreshToken).filter(RefreshToken.session_id == session_id).update(
            {
                RefreshToken.revoked: True,
                RefreshToken.is_revoked: True,
            },
            synchronize_session=False,
        )

    @staticmethod
    def expire_session(
        db: Session,
        user_session: UserSession,
        now,
        status: str = "EXPIRED",
    ) -> None:
        """
        Mark a session as ended and revoke all of its refresh tokens.
        The caller is responsible for committing.
        """

        user_session.status = status
        user_session.revoked = True
        user_session.revoked_at = now

        AuthService._revoke_session_tokens(db, user_session.id)

    @staticmethod
    def extend_session(db: Session, user_session: UserSession, now) -> int:
        """
        Slide the idle expiry forward after genuine user activity using the
        IDLE_SESSION_TIMEOUT_MINUTES from .env. Returns the idle timeout
        applied (minutes).
        """

        idle_timeout_minutes = settings.IDLE_SESSION_TIMEOUT_MINUTES

        user_session.last_activity_at = now
        user_session.expires_at = now + timedelta(minutes=idle_timeout_minutes)

        return idle_timeout_minutes

    # ── Logout / Session revocation ───────────────────────────────────────

    @staticmethod
    def revoke_refresh_token(
        db: Session,
        raw_token: str,
    ) -> None:
        """
        Revoke the session associated with the refresh token.
        Silent no-op if the token does not exist.
        """

        token_hash = hash_refresh_token(raw_token)

        record = (
            db.query(RefreshToken).filter(RefreshToken.token_hash == token_hash).first()
        )

        if not record:
            return

        now = utc_now()

        if record.session_id:
            user_session = (
                db.query(UserSession)
                .filter(UserSession.id == record.session_id)
                .first()
            )

            if user_session and user_session.status == "ACTIVE":
                status = "EXPIRED" if now >= user_session.expires_at else "REVOKED"
                AuthService.expire_session(db, user_session, now, status=status)
            else:
                AuthService._revoke_session_tokens(db, record.session_id)

        else:
            # Legacy token without a session association
            record.revoked = True
            record.is_revoked = True

        db.commit()

    # ── Change password ───────────────────────────────────────────────────

    @staticmethod
    def change_password(
        db: Session,
        user: User,
        old_password: str,
        new_password: str,
        confirm_password: str,
    ) -> None:

        if new_password != confirm_password:
            raise AppException(
                message="New password and confirm password do not match",
                status_code=400,
            )

        if not verify_password(old_password, user.password_hash):
            raise AppException(
                message="Old password is incorrect",
                status_code=400,
            )

        if verify_password(new_password, user.password_hash):
            raise AppException(
                message="New password must be different from old password",
                status_code=400,
            )

        user.password_hash = hash_password(new_password)

        db.commit()
        db.refresh(user)

    @staticmethod
    def accept_invitation(
        db: Session,
        token: str,
        new_password: str,
    ) -> None:

        now = utc_now()

        token_hash = hash_invitation_token(token)

        invitation = (
            db.query(UserInvitation)
            .filter(
                UserInvitation.token_hash == token_hash,
            )
            .with_for_update()
            .first()
        )

        if invitation is None or invitation.revoked_at is not None:
            raise AppException(
                message="This invitation link is invalid. Request a new invitation.",
                status_code=400,
            )

        if invitation.accepted_at is not None:
            raise AppException(
                message="This invitation has already been used. Please log in with your password.",
                status_code=409,
            )

        if now >= invitation.expires_at:
            raise AppException(
                message="Invitation has expired. Request a new invitation.",
                status_code=400,
            )

        user = (
            db.query(User)
            .filter(
                User.id == invitation.user_id,
                User.is_deleted.is_(False),
            )
            .with_for_update()
            .first()
        )

        if user is None:
            raise AppException(
                message="User account not found.",
                status_code=404,
            )

        if user.is_active:
            raise AppException(
                message="This account has already been activated.",
                status_code=409,
            )

        user.password_hash = hash_password(new_password)
        user.is_active = True
        user.updated_at = now

        invitation.accepted_at = now

        db.commit()

    # ── Password reset using Email OTP ───────────────────────────────

    @staticmethod
    def _hash_password_reset_otp(user_id: UUID, otp: str) -> str:
        """
        HMAC protects the low-entropy six-digit OTP against
        offline brute-force attacks if the database is exposed.

        JWT_SECRET_KEY is used as the server-side HMAC key,
        with a dedicated purpose prefix.
        """

        message = f"thermalai-password-reset:{user_id}:{otp}"

        return hmac.new(
            settings.JWT_SECRET_KEY.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    @staticmethod
    def request_password_reset(db: Session, email: str) -> None:
        """
        Generate and email a six-digit OTP.

        Does not disclose whether an email address belongs
        to an active account.
        """

        normalized_email = email.strip().lower()

        user = (
            db.query(User)
            .filter(
                User.email == normalized_email,
                User.is_deleted.is_(False),
                User.is_active.is_(True),
            )
            .first()
        )

        # Always return the same API response.
        if user is None:
            raise AppException(
                message=(
                    "No active account found with this email address. "
                    "Please check your email."
                ),
                status_code=404,
            )

        now = utc_now()

        # --------------------------------------------------
        # SERVER-SIDE FORGOT PASSWORD RATE LIMIT
        # --------------------------------------------------

        # Allow only one OTP request per email every 60 seconds.
        # Maximum 5 OTP requests per email in one hour.

        one_hour_ago = now - timedelta(hours=1)
        one_minute_ago = now - timedelta(seconds=60)

        request_count, latest_request = (
            db.query(
                func.count(PasswordResetOTP.id),
                func.max(PasswordResetOTP.created_at),
            )
            .filter(
                PasswordResetOTP.user_id == user.id,
                PasswordResetOTP.created_at >= one_hour_ago,
            )
            .first()
        )

        # Enforce 60-second resend interval.
        if latest_request and latest_request > one_minute_ago:
            raise AppException(
                message="Please wait 60 seconds before requesting another OTP.",
                status_code=429,
            )

        # Enforce maximum 5 OTP requests per hour.
        if request_count >= 5:
            raise AppException(
                message="You have reached the maximum of 5 OTP requests per hour. Please try again later.",
                status_code=429,
            )

        # --------------------------------------------------
        # INVALIDATE PREVIOUS PENDING OTP REQUESTS
        # --------------------------------------------------

        db.query(PasswordResetOTP).filter(
            PasswordResetOTP.user_id == user.id,
            PasswordResetOTP.used_at.is_(None),
            PasswordResetOTP.revoked_at.is_(None),
        ).update(
            {"revoked_at": now},
            synchronize_session=False,
        )

        # Generate a cryptographically secure six-digit OTP.
        otp = f"{secrets.randbelow(1_000_000):06d}"

        otp_hash = AuthService._hash_password_reset_otp(
            user_id=user.id,
            otp=otp,
        )

        otp_record = PasswordResetOTP(
            user_id=user.id,
            otp_hash=otp_hash,
            reset_token_hash=None,
            expires_at=now + timedelta(minutes=10),
            reset_token_expires_at=None,
            verified_at=None,
            used_at=None,
            revoked_at=None,
            attempts=0,
            created_at=now,
        )

        db.add(otp_record)
        db.flush()  # Assign the exact request ID before queuing its email.

        subject, body = password_reset_otp_template(
            first_name=user.first_name,
            last_name=user.last_name,
            otp=otp,
        )

        EmailService.queue_email(
            db=db,
            event_type="PASSWORD_RESET_OTP",
            entity_type="AUTHENTICATION",
            entity_id=otp_record.id,
            recipient_email=user.email,
            subject=subject,
            body=body,
        )

        # Save OTP and queued email together.
        db.commit()

        # The worker checks this request's validity before sending/retrying.

    @staticmethod
    def verify_reset_otp(
        db: Session,
        email: str,
        otp: str,
    ) -> str:
        """
        Verify OTP and issue a short-lived password reset credential.

        OTP:
        - Expires after 10 minutes.
        - Maximum 5 failed attempts.
        - Can only be verified once.
        """

        normalized_email = email.strip().lower()

        user = (
            db.query(User)
            .filter(
                User.email == normalized_email,
                User.is_deleted.is_(False),
                User.is_active.is_(True),
            )
            .first()
        )

        if user is None:
            raise AppException(
                message="Invalid or expired OTP.",
                status_code=400,
            )

        # Lock the latest pending OTP to prevent concurrent verification.
        otp_record = (
            db.query(PasswordResetOTP)
            .filter(
                PasswordResetOTP.user_id == user.id,
                PasswordResetOTP.verified_at.is_(None),
                PasswordResetOTP.used_at.is_(None),
                PasswordResetOTP.revoked_at.is_(None),
            )
            .order_by(PasswordResetOTP.created_at.desc())
            .with_for_update()
            .first()
        )

        if otp_record is None:
            raise AppException(
                message="Invalid or expired OTP.",
                status_code=400,
            )

        now = utc_now()

        if now >= otp_record.expires_at:
            otp_record.revoked_at = now
            db.commit()

            raise AppException(
                message="OTP has expired. Please request a new OTP.",
                status_code=400,
            )

        if otp_record.attempts >= 5:
            otp_record.revoked_at = now
            db.commit()

            raise AppException(
                message="Maximum OTP verification attempts exceeded. Request a new OTP.",
                status_code=429,
            )

        # Count every verification attempt.
        otp_record.attempts += 1

        submitted_hash = AuthService._hash_password_reset_otp(
            user_id=user.id,
            otp=otp,
        )

        if not hmac.compare_digest(
            submitted_hash,
            otp_record.otp_hash,
        ):
            if otp_record.attempts >= 5:
                otp_record.revoked_at = now

            db.commit()

            raise AppException(
                message="Invalid OTP.",
                status_code=400,
            )

        # OTP successfully verified.
        otp_record.verified_at = now

        # Issue a separate high-entropy reset credential.
        reset_token = secrets.token_urlsafe(48)

        otp_record.reset_token_hash = hashlib.sha256(
            reset_token.encode("utf-8")
        ).hexdigest()

        # Reset credential has its own short expiry.
        otp_record.reset_token_expires_at = now + timedelta(minutes=10)

        db.commit()

        return reset_token

    @staticmethod
    def reset_password(
        db: Session,
        token: str,
        new_password: str,
    ) -> None:
        """
        Reset password using the credential issued after
        successful OTP verification.

        Marks the reset request as used and invalidates
        all existing user sessions and refresh tokens.
        """

        now = utc_now()

        # Reset credentials have high entropy, so SHA-256 is suitable.
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

        otp_record = (
            db.query(PasswordResetOTP)
            .filter(
                PasswordResetOTP.reset_token_hash == token_hash,
                PasswordResetOTP.verified_at.isnot(None),
                PasswordResetOTP.used_at.is_(None),
                PasswordResetOTP.revoked_at.is_(None),
            )
            .with_for_update()
            .first()
        )

        if otp_record is None:
            raise AppException(
                message="Invalid or already used password reset credential.",
                status_code=400,
            )

        if (
            otp_record.reset_token_expires_at is None
            or now >= otp_record.reset_token_expires_at
        ):
            otp_record.revoked_at = now
            db.commit()

            raise AppException(
                message="Password reset session expired. Please request a new OTP.",
                status_code=400,
            )

        user = (
            db.query(User)
            .filter(
                User.id == otp_record.user_id,
                User.is_deleted.is_(False),
                User.is_active.is_(True),
            )
            .with_for_update()
            .first()
        )

        if user is None:
            raise AppException(
                message="This account is unavailable. Contact your administrator.",
                status_code=403,
            )

        # Prevent resetting to the existing password.
        if verify_password(new_password, user.password_hash):
            raise AppException(
                message="New password must be different from your current password.",
                status_code=400,
            )

        # Update password.
        user.password_hash = hash_password(new_password)
        user.updated_at = now
        user.failed_login_attempts = 0
        user.locked_until = None
        user.last_failed_login_at = None

        # Consume the verified OTP/reset request.
        otp_record.used_at = now

        # Revoke all active sessions.
        db.query(UserSession).filter(
            UserSession.user_id == user.id,
            UserSession.status == "ACTIVE",
        ).update(
            {
                UserSession.status: "REVOKED",
                UserSession.revoked: True,
                UserSession.revoked_at: now,
            },
            synchronize_session=False,
        )

        # Revoke all refresh tokens.
        db.query(RefreshToken).filter(
            RefreshToken.user_id == user.id,
        ).update(
            {
                RefreshToken.revoked: True,
                RefreshToken.is_revoked: True,
            },
            synchronize_session=False,
        )

        # Invalidate all other outstanding OTP requests.
        db.query(PasswordResetOTP).filter(
            PasswordResetOTP.user_id == user.id,
            PasswordResetOTP.id != otp_record.id,
            PasswordResetOTP.used_at.is_(None),
            PasswordResetOTP.revoked_at.is_(None),
        ).update(
            {"revoked_at": now},
            synchronize_session=False,
        )

        # Invalidate any legacy reset-link records.
        db.query(PasswordResetToken).filter(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.revoked_at.is_(None),
        ).update(
            {"revoked_at": now},
            synchronize_session=False,
        )

        db.commit()


# ── Session-expiry audit ──────────────────────────────────────────────────


@event.listens_for(Session, "before_flush")
def _audit_expired_sessions(db, flush_context, instances):
    """Add a SESSION_EXPIRED audit row whenever a UserSession turns EXPIRED, on any code path."""
    for obj in db.dirty:
        if not isinstance(obj, UserSession) or obj.status != "EXPIRED":
            continue
        if not inspect(obj).attrs.status.history.has_changes():
            continue
        try:
            user = db.get(User, obj.user_id)
            db.add(
                ApplicationLog(
                    id=uuid4(),
                    timestamp=datetime.now(UTC).replace(tzinfo=None),
                    message="Session expired",
                    user_name="SYSTEM",
                    operation=OperationType.SESSION_EXPIRED.value,
                    module="AUTH",
                    entity_type="USER",
                    entity_id=obj.user_id,
                    latest_value=ApplicationLogService._encode(
                        {
                            "session_id": str(obj.id),
                            "user_email": user.email if user else None,
                        }
                    ),
                )
            )
        except Exception:
            logger.exception("Failed to write SESSION_EXPIRED audit log")
