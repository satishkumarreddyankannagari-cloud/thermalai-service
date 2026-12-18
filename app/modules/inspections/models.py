from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class Inspection(Base):
    __tablename__ = "inspections"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )

    inspection_number: Mapped[str] = mapped_column(
        String(30), nullable=False, unique=True
    )

    ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("tickets.id"),
        nullable=False,
        index=True,
    )

    asset_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("assets.id"),
        nullable=False,
    )

    application_type: Mapped[str] = mapped_column(
        String(100), nullable=False
    )

    status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="PENDING"
    )

    report_details: Mapped[dict | None] = mapped_column(
        JSON, nullable=True
    )

    # Selected report template for this inspection
    report_template_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("report_templates.id"),
        nullable=True,
        index=True,
    )

    severity_profile_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "severity_configurations.id",
            name="fk_inspection_severity_profile",
            ondelete="RESTRICT",
        ),
        nullable=True,
        index=True,
    )

    severity_profile_snapshot: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
    )

    severity_profile_assigned_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    severity_profile_assigned_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "users.id",
            name="fk_inspection_severity_actor",
            ondelete="RESTRICT",
        ),
        nullable=True,
        index=True,
    )

    # Permanent first-start marker. Re-upload and report-reset operations
    # must not clear it.
    analysis_started_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    @property
    def severity_profile_name(self) -> str | None:
        snapshot = self.severity_profile_snapshot
        return snapshot.get("name") if isinstance(snapshot, dict) else None

    @property
    def standards_approval(self) -> dict | None:
        snapshot = self.severity_profile_snapshot
        if not isinstance(snapshot, dict):
            return None
        approval = snapshot.get("standards_profile")
        return approval if isinstance(approval, dict) else None

    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False
    )

    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    preliminary_alerts: Mapped[list | None] = mapped_column(
        JSON, nullable=True
    )

class InspectionReportVersion(Base):
    """Immutable snapshot of an inspection report at each engineer save/submit."""

    __tablename__ = "inspection_report_versions"
    __table_args__ = (UniqueConstraint("inspection_id", "version_number", name="uq_inspection_report_version"),)

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    inspection_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("inspections.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    version_number: Mapped[int] = mapped_column(nullable=False)
    report_details: Mapped[dict] = mapped_column(JSON, nullable=False)
    version_status: Mapped[str] = mapped_column(String(30), nullable=False, default="DRAFT")
    created_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reviewed_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_remarks: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class InspectionReportComment(Base):
    """Comments attached to a particular immutable report version."""

    __tablename__ = "inspection_report_comments"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    version_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("inspection_report_versions.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    field_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    comment_text: Mapped[str] = mapped_column(String(4000), nullable=False)
    created_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


# ── REPT-10 — Released report versions (immutable + SHA-256 checksum) ─────────

class ReleasedReportVersion(Base):
    """
    One record per released-to-customer version of an inspection report.

    Once a report is shared with the customer (ticket status → REPORT_SHARED),
    the backend:
      1. Generates the PDF.
      2. Stores it in Object-Lock-enabled storage.
      3. Computes SHA-256 of the PDF bytes and writes it here.

    Any subsequent change must call /supersede which:
      - Sets superseded_by on the current record.
      - Creates a new ReleasedReportVersion (is_current=True).
      - Records the reason and reviewer on the NEW record.
    """

    __tablename__ = "released_report_versions"
    __table_args__ = (
        UniqueConstraint(
            "inspection_id", "version_number",
            name="uq_released_report_version",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    inspection_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("inspections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = mapped_column(nullable=False, default=1)

    # SHA-256 hex digest of the released PDF (64 chars)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)

    # When and by whom the release was recorded
    released_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    released_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )

    # Supersede chain — points to the NEWER version that replaced this one
    superseded_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), nullable=True
    )

    # Reason and reviewer are set on the NEW version when superseding
    supersede_reason: Mapped[str | None] = mapped_column(
        String(2000), nullable=True
    )
    supersede_reviewer: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
    superseded_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    # True for the latest version; False for all superseded ones
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )

    # MinIO/S3 storage path for the locked PDF
    pdf_storage_url: Mapped[str | None] = mapped_column(
        String(1000), nullable=True
    )
