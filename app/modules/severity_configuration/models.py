from app.common.utils import utc_now
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.core.database import Base


class DefectClass(Base):
    """Dedicated table for AI defect-class definitions.

    Replaces the two ``common_config_options`` rows that were previously
    used per defect class (dropdown_key="defect_class" for the label and
    dropdown_key="defect_class_severity" for the default severity).
    """

    __tablename__ = "defect_classes"

    __table_args__ = (
        UniqueConstraint("ai_key", name="uq_defect_class_ai_key"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    # The exact string the AI model returns, e.g. "broken_cracked"
    ai_key: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    # Human-readable label shown in the UI, e.g. "Broken / Cracked"
    display_label: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
    )

    # Default severity assigned when this defect class is detected,
    # e.g. "Critical", "Major", "Minor", "Advisory"
    default_severity: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="Advisory",
    )

    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("1"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )


class SeverityConfiguration(Base):
    __tablename__ = "severity_configurations"

    __table_args__ = (
        Index("ix_severity_config_scheme", "classification_scheme"),
        Index("ix_severity_config_equipment", "equipment_category"),
        Index("ix_severity_config_client", "client_id"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    classification_scheme: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    edition: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    equipment_category: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    measurement_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    comparison_method: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    unit: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    client_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("clients.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="INACTIVE",
        server_default=text("'INACTIVE'"),
        index=True,
    )

    is_deleted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("0"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    severity_bands: Mapped[list["SeverityBand"]] = relationship(
        "SeverityBand",
        back_populates="configuration",
        cascade="all, delete-orphan",
        order_by="SeverityBand.priority",
    )


class SeverityBand(Base):
    __tablename__ = "severity_bands"

    __table_args__ = (
        UniqueConstraint(
            "configuration_id",
            "priority",
            name="uq_severity_band_priority",
        ),
        UniqueConstraint(
            "configuration_id",
            "severity",
            name="uq_severity_band_severity",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    configuration_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "severity_configurations.id",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )

    priority: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    severity: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    min_value: Mapped[float] = mapped_column(
        Float,
        nullable=False,
    )

    max_value: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
    )

    action: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    configuration: Mapped["SeverityConfiguration"] = relationship(
        "SeverityConfiguration",
        back_populates="severity_bands",
    )