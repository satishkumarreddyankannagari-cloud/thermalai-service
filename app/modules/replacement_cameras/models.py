from app.common.utils import utc_now
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class ReplacementCameraRequest(Base):
    """A Site Engineer's request to replace the camera assigned to a ticket.

    Camera specifications are snapshotted on the request so the review record
    remains understandable even if a global camera profile is later edited.
    For NEW_PROFILE requests, replacement_profile_id is populated only after
    approval creates or reuses the corresponding global profile.
    """

    __tablename__ = "replacement_camera_requests"
    __table_args__ = (
        Index(
            "ix_replacement_camera_requests_ticket_status_submitted",
            "ticket_id",
            "status",
            "submitted_at",
        ),
        Index(
            "ix_replacement_camera_requests_status_submitted",
            "status",
            "submitted_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("tickets.id"), nullable=False, index=True
    )
    existing_camera_profile_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("thermal_camera_profiles.id"),
        nullable=False,
    )
    # For EXISTING_PROFILE this is set at submission. For NEW_PROFILE it is
    # set after Admin approval creates/reuses a global profile.
    replacement_profile_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("thermal_camera_profiles.id"),
        nullable=True,
    )
    request_type: Mapped[str] = mapped_column(String(30), nullable=False)

    manufacturer: Mapped[str] = mapped_column(String(150), nullable=False)
    model: Mapped[str] = mapped_column(String(150), nullable=False)
    resolution_width: Mapped[int] = mapped_column(Integer, nullable=False)
    resolution_height: Mapped[int] = mapped_column(Integer, nullable=False)
    default_emissivity: Mapped[float] = mapped_column(Float, nullable=False)
    accuracy: Mapped[str | None] = mapped_column(String(100), nullable=True)
    supported_format: Mapped[str | None] = mapped_column(String(150), nullable=True)

    replacement_reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="PENDING_APPROVAL", index=True
    )
    submitted_by: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=False
    )
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now
    )
    reviewed_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_profile_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("thermal_camera_profiles.id"),
        nullable=True,
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, onupdate=utc_now
    )
