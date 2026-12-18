from datetime import date, datetime
from uuid import UUID

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid, utc_now
from app.models.base import Base
from sqlalchemy import JSON, Date, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column


class StandardsProfileVersion(Base):
    __tablename__ = "standards_profile_versions"
    __table_args__ = (
        UniqueConstraint(
            "severity_profile_id", "version_number",
            name="uq_standards_profile_version",
        ),
        Index(
            "ix_standards_profile_effective",
            "severity_profile_id", "effective_from", "version_number",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid,
    )
    severity_profile_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("severity_configurations.id", ondelete="RESTRICT"),
    )
    version_number: Mapped[int]
    edit_number: Mapped[int] = mapped_column(default=1)

    name: Mapped[str] = mapped_column(String(150))
    standard_identifier: Mapped[str] = mapped_column(String(80))
    standard_edition: Mapped[str] = mapped_column(String(30))
    standard_locator: Mapped[str | None] = mapped_column(String(80))
    effective_from: Mapped[date] = mapped_column(Date)
    rules: Mapped[dict] = mapped_column(JSON)

    supersedes_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("standards_profile_versions.id", ondelete="RESTRICT"),
    )
    copied_from_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("standards_profile_versions.id", ondelete="RESTRICT"),
    )
    approved_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id", ondelete="RESTRICT"),
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    discarded_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
