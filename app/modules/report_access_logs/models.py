from app.common.utils import utc_now

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class ReportAccessLog(Base):
    __tablename__ = "report_access_logs"

    __table_args__ = (
        Index("ix_report_access_ticket", "ticket_id"),
        Index("ix_report_access_inspection", "inspection_id"),
        Index("ix_report_access_user", "user_id"),
        Index("ix_report_access_action", "action"),
        Index("ix_report_access_timestamp", "accessed_at"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("tickets.id"),
        nullable=False,
    )

    inspection_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("inspections.id"),
        nullable=False,
    )

    # Exact immutable report snapshot that was accessed (ST-118).
    report_version_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        nullable=True,
    )

    version_number: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    # Snapshot of report status when accessed.
    report_status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
    )

    user_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    user_email: Mapped[str] = mapped_column(
        String(320),
        nullable=False,
    )

    user_role: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    action: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    accessed_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )

    ip_address: Mapped[str | None] = mapped_column(
        String(45),
        nullable=True,
    )

    user_agent: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )
