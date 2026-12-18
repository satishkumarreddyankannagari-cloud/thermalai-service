from __future__ import annotations

from app.common.utils import utc_now

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base
from app.modules.configuration_versioning.mixins import ConfigVersionMixin


class ApplicationDefectClassMapping(Base):
    """Application-specific availability and presentation for an AI class.

    DefectClass remains the existing shared AI class master. This mapping says
    which application model is allowed to emit/use that class. Optional
    overrides make the mapping extensible if a later application needs a
    different label or default severity for the same shared class record.
    """

    __tablename__ = "application_defect_class_mappings"
    __table_args__ = (
        UniqueConstraint(
            "application_type_id",
            "defect_class_id",
            name="uq_app_defect_map_application_defect",
        ),
        Index(
            "ix_app_defect_map_application_active",
            "application_type_id",
            "is_active",
            "is_recommendable",
        ),
        Index("ix_app_defect_map_defect", "defect_class_id"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    application_type_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("common_config_options.id", ondelete="RESTRICT"),
        nullable=False,
    )
    defect_class_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("defect_classes.id", ondelete="RESTRICT"),
        nullable=False,
    )
    display_label_override: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )
    default_severity_override: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    # `normal` is mapped because it is an AI output class, but it is not an
    # actionable failure mode and therefore cannot have a recommendation.
    is_recommendable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    application_type = relationship("DropdownOption", lazy="joined")
    defect_class = relationship("DefectClass", lazy="joined")


class RecommendationLibraryEntry(ConfigVersionMixin, Base):
    """Approved text keyed by application, failure mode, severity and scope."""

    __tablename__ = "recommendation_library_entries"
    __table_args__ = (
        Index(
            "ix_rec_library_lookup",
            "application_type_id",
            "defect_class_id",
            "severity",
            "is_active",
        ),
        Index(
            "ix_rec_library_customer_lookup",
            "customer_id",
            "application_type_id",
            "defect_class_id",
            "severity",
            "is_active",
        ),
        Index("ix_rec_library_deleted_active", "is_deleted", "is_active"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    application_type_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("common_config_options.id", ondelete="RESTRICT"),
        nullable=False,
    )
    defect_class_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("defect_classes.id", ondelete="RESTRICT"),
        nullable=False,
    )
    severity: Mapped[str] = mapped_column(String(100), nullable=False)
    # NULL = global entry; non-NULL = one customer-specific override.
    customer_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("clients.id", ondelete="RESTRICT"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    recommendation_text: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    # Soft delete retains configuration history and historical report references.
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    application_type = relationship(
        "DropdownOption", foreign_keys=[application_type_id], lazy="joined"
    )
    defect_class = relationship(
        "DefectClass", foreign_keys=[defect_class_id], lazy="joined"
    )
    customer = relationship("Client", foreign_keys=[customer_id], lazy="joined")
