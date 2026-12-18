from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_recipient_created", "recipient_user_id", "created_at"),
        Index("ix_notifications_recipient_unread", "recipient_user_id", "is_read"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    recipient_user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=False, index=True
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
    ticket_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("tickets.id"), nullable=True, index=True
    )
    notification_type: Mapped[str] = mapped_column(
        String(80), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
