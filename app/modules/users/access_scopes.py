"""Generic client/site access grants (not a story-specific table)."""
from uuid import UUID

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class UserAccessScope(Base):
    __tablename__ = "user_access_scopes"
    __table_args__ = (UniqueConstraint("user_id", "client_id", "site_id", name="uq_user_scope"),)
    id: Mapped[UUID] = mapped_column(UUIDBinary(), primary_key=True, default=generate_uuid)
    user_id: Mapped[UUID] = mapped_column(UUIDBinary(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[UUID] = mapped_column(UUIDBinary(), ForeignKey("clients.id"), nullable=False, index=True)
    site_id: Mapped[UUID | None] = mapped_column(UUIDBinary(), ForeignKey("sites.id"), nullable=True, index=True)
