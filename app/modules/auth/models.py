
from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Integer,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.core.database import Base


class UserSession(Base):
    """Stores an individual authenticated user session."""

    __tablename__ = "user_sessions"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        index=True,
    )

    revoked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        default=None,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="ACTIVE",
        server_default="ACTIVE",
    )

    last_refresh_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        default=None,
    )

    access_token_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        default=None,
    )


class RefreshToken(Base):
    """Stores hashed refresh tokens issued to users."""

    __tablename__ = "refresh_tokens"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    # SHA-256 hash of the raw token.
    token_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
    )

    user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    session_id: Mapped[Optional[UUID]] = mapped_column(
        UUIDBinary(),
        ForeignKey("user_sessions.id"),
        nullable=True,
        index=True,
        default=None,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    last_used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
        default=None,
    )

    revoked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    # Legacy column retained for compatibility.
    is_revoked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

 
class RefreshTokenRotation(Base):
    """
    Records refresh-token rotation.
    The successor raw token is stored only as encrypted ciphertext.
    """
 
    __tablename__ = "refresh_token_rotations"

 
    predecessor_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("refresh_tokens.id"),
        primary_key=True,
    )
 
    successor_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("refresh_tokens.id"),
        nullable=False,
    )

    # Associate each rotation with its authenticated session.
    session_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("user_sessions.id"),
        nullable=False,
        index=True,
    )
    sealed_successor: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
    )
 
    rotated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )



class UserInvitation(Base):
    """Stores single-use user invitation tokens."""

    __tablename__ = "user_invitations"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    # Store only the SHA-256 token hash.
    token_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    accepted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )

    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    __table_args__ = (
        Index(
            "ix_user_invitations_user_pending",
            "user_id",
            "accepted_at",
            "revoked_at",
        ),
    )


class PasswordResetToken(Base):
    """Stores single-use password reset tokens as SHA-256 hashes."""

    __tablename__ = "password_reset_tokens"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    token_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )

    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

class PasswordResetOTP(Base):
    """
    Stores OTP-based password reset requests.

    Only hashed OTPs and hashed reset credentials
    are stored in the database.
    """

    __tablename__ = "password_reset_otps"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    # HMAC hash of the 6-digit OTP.
    otp_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    # Created only after successful OTP verification.
    reset_token_hash: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        unique=True,
        index=True,
    )

    # OTP expiration timestamp (10 minutes).
    expires_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    # Reset credential expiration timestamp.
    reset_token_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Timestamp when OTP was successfully verified.
    verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Timestamp when password reset was completed.
    used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Timestamp when OTP/reset request was invalidated.
    revoked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime,
        nullable=True,
    )

    # Failed OTP verification attempts.
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    __table_args__ = (
        Index(
            "ix_password_reset_otps_user_pending",
            "user_id",
            "used_at",
            "revoked_at",
        ),
    )
