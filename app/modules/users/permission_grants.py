"""Per-user permission ceilings for delegated accounts (role_permissions is unchanged)."""
from uuid import UUID
from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base

class UserPermissionGrant(Base):
    __tablename__ = "user_permission_grants"
    __table_args__ = (UniqueConstraint("user_id", "permission_id", name="uq_user_permission_grant"),)
    id: Mapped[UUID] = mapped_column(UUIDBinary(), primary_key=True, default=generate_uuid)
    user_id: Mapped[UUID] = mapped_column(UUIDBinary(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    permission_id: Mapped[UUID] = mapped_column(UUIDBinary(), ForeignKey("permissions.id"), nullable=False, index=True)
