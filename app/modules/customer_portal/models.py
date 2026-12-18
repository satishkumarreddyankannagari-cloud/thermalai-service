from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class CustomerServiceRequest(Base):
    __tablename__ = "customer_service_requests"

    id: Mapped[UUID] = mapped_column(UUIDBinary(), primary_key=True, default=generate_uuid)
    customer_user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    source_inspection_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("inspections.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    source_ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("tickets.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    asset_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("assets.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    panel_index: Mapped[int | None] = mapped_column(nullable=True)
    finding_label: Mapped[str | None] = mapped_column(String(500), nullable=True)
    request_type: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    ticket_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("tickets.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    reviewed_by_user_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
