from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    JSON,
    String,
    Text,
    BigInteger,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import Enum
from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    ticket_number: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        unique=True,
    )

    customer_user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
    )

    client_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("clients.id"),
        nullable=False,
    )

    site_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("sites.id"),
        nullable=False,
    )

    title: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    scope_note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    priority: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    due_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )

    application_types: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    camera_profile_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("thermal_camera_profiles.id"),
        nullable=True,
    )

    assigned_site_engineer_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="OPEN",
    )
    status_before_hold: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    # exception_reason: Mapped[str | None] = mapped_column(
    #     Text,
    #     nullable=True,
    # )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    # SLA timestamps for tracking
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    site_visited_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    report_delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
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


class TicketAsset(Base):
    __tablename__ = "ticket_assets"

    ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("tickets.id"),
        primary_key=True,
    )

    asset_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("assets.id"),
        primary_key=True,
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


class TicketSchedule(Base):
    __tablename__ = "ticket_schedules"

    __table_args__ = (
        UniqueConstraint(
            "ticket_id",
            name="uq_ticket_schedules_ticket_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    schedule_number: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        unique=True,
    )

    ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("tickets.id"),
        nullable=False,
        index=True,
    )

    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    created_by: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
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


class TicketHistory(Base):
    __tablename__ = "ticket_status_history"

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

    from_status_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("ticket_statuses.id"),
        nullable=True,
    )

    to_status_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("ticket_statuses.id"),
        nullable=False,
    )

    changed_by: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
    )

    changed_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )
    reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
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
# Statuses where the report is visible / has been shared with the customer.
REPORT_SHARED_STATUSES: frozenset[str] = frozenset(
    {
        "REPORT_SHARED",
        "AWAITING_CUSTOMER_ACKNOWLEDGEMENT",
        "CLOSED",
    }
)


class TicketExceptionRequest(Base):
    __tablename__ = "ticket_exception_requests"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("tickets.id"),
        nullable=False,
        index=True,
    )

    requested_action: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    # Status before Admin requested HOLD/CANCEL.
    previous_status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    request_reason: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    request_status: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="PENDING_ENGINEER_RESPONSE",
    )

    requested_by: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
    )

    requested_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    acknowledged_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )

    acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    conflict_type: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
    )

    conflict_reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    conflict_reported_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )

    conflict_reported_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    admin_decision: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

    admin_decision_reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    decided_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )

    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    visit_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime,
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


class ReportAcknowledgement(Base):
    """Customer acknowledgement of a shared report. One per ticket, never changed.
    User details are copied so the record survives a rename or deactivation."""

    __tablename__ = "report_acknowledgements"

    __table_args__ = (
        UniqueConstraint(
            "ticket_id",
            name="uq_report_acknowledgements_ticket_id",
        ),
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
        index=True,
    )

    acknowledged_by: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
    )

    user_name: Mapped[str] = mapped_column(String(255), nullable=False)
    user_email: Mapped[str] = mapped_column(String(320), nullable=False)
    user_role: Mapped[str] = mapped_column(String(100), nullable=False)

    acknowledged_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    # Approved report version(s) the customer acknowledged.
    report_versions: Mapped[list | None] = mapped_column(
        JSON,
        nullable=True,
    )

    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)


class TicketReassignment(Base):
    """ST-056: one row per Admin reassignment (who, from, to, why, when).
    Linked to the ticket_status_history row written by the same reassign."""

    __tablename__ = "ticket_reassignments"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("tickets.id"),
        nullable=False,
        index=True,
    )

    history_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("ticket_status_history.id"),
        nullable=True,
    )

    from_assignee_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )

    to_assignee_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
    )

    reason: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    reassigned_by: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
    )

    reassigned_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )
