from datetime import datetime
from uuid import UUID
from sqlalchemy import Boolean, DateTime, ForeignKey, String, Integer
from sqlalchemy.orm import Mapped, mapped_column
from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base

class User(Base):
    __tablename__ = "users"
    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )
    first_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    last_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    email: Mapped[str] = mapped_column(
        String(320),
        nullable=False,
        unique=True,
    )
    password_hash: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    country_code: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )
    phone: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        unique=True,
    )
    country: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    state: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    city: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )
    postal_code: Mapped[str | None] = mapped_column(String(20), nullable=True)

    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="UTC",
    )
    role_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("roles.id"),
        nullable=False,
        index=True,
    )
    # Owner/inviter is captured by the backend, not trusted from request bodies.
    created_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True, index=True,
    )
    # Existing users keep normal role-based permissions.
    delegated_permissions_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
    )
    data_scope_mode: Mapped[str] = mapped_column(
        String(12),
        nullable=False,
        default="ALL",
        server_default="ALL",
    )
    client_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("clients.id"),
        nullable=True,
        index=True,
    )
    site_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("sites.id"),
        nullable=True,
        index=True,
    )
    site_name: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )
    failed_login_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    locked_until: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )
    last_failed_login_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    is_deleted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )
    @property
    def name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()
