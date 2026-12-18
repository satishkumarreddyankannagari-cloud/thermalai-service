import json
from datetime import datetime
from uuid import UUID
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid, utc_now
from app.models.base import Base
from app.modules.configuration_versioning.mixins import ConfigVersionMixin


class ImageTypesJSONText(TypeDecorator):
    """Write JSON compatible with both MySQL JSON and legacy text columns."""

    impl = String(100)
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect) -> str | None:
        if value is None:
            return None

        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = value
        if isinstance(parsed, str):
            parsed = parsed.split(",")
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise ValueError("Allowed image types must be a list of strings")
        return json.dumps([item.strip() for item in parsed if item.strip()])


# =========================================================
# TICKET STATUS CATEGORY
# =========================================================

class TicketStatusCategory(ConfigVersionMixin, Base):
    __tablename__ = "ticket_status_categories"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    name: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        unique=True,
    )

    description: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="",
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
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    # back-ref so we can guard deletion
    statuses: Mapped[list["TicketStatus"]] = relationship(
        "TicketStatus",
        back_populates="category_rel",
    )


class TicketStatus(ConfigVersionMixin, Base):
    __tablename__ = "ticket_statuses"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        unique=True,
    )

    # FK to ticket_status_categories — replaces the old text column
    category_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("ticket_status_categories.id", onupdate="CASCADE", ondelete="RESTRICT"),
        nullable=False,
    )

    category_rel: Mapped["TicketStatusCategory"] = relationship(
        "TicketStatusCategory",
        back_populates="statuses",
        lazy="joined",
    )

    is_initial: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    is_terminal: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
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
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )


class TicketStatusTransition(Base):
    __tablename__ = "ticket_status_transitions"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    from_status_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("ticket_statuses.id"),
        nullable=False,
    )

    to_status_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("ticket_statuses.id"),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )


class TicketTransitionRole(Base):
    __tablename__ = "ticket_transition_roles"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    transition_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("ticket_status_transitions.id"),
        nullable=False,
    )

    role_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )
class DropdownOption(ConfigVersionMixin, Base):
    __tablename__ = "common_config_options"

    __table_args__ = (
        UniqueConstraint(
            "dropdown_key",
            "value",
            name="uq_dropdown_key_value",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    dropdown_key: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    value: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    description: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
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
    )

    # ── AI service config (only set when dropdown_key = "application_type") ──
    # ai_service_key  → matches the key in SERVICE_URL_MAP in config.py
    #                   e.g. "solar", "electric", "transformer"
    #                   NULL means this application type has no AI support
    # allowed_image_types → JSON array stored as text, e.g. '["flir", "optical"]'
    #                       NULL when ai_service_key is NULL
    ai_service_key: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        default=None,
    )

    allowed_image_types: Mapped[str | None] = mapped_column(
        ImageTypesJSONText(),
        nullable=True,
        default=None,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

class SiteManufacturer(ConfigVersionMixin, Base):
    __tablename__ = "site_manufacturers"

    __table_args__ = (
        UniqueConstraint(
            "site_id",
            "name",
            name="uq_site_manufacturer_name",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    site_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "sites.id",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        nullable=True,
        index=True,
    )

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    asset_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("assets.id", ondelete="SET NULL", onupdate="CASCADE"),
        nullable=True,
        index=True,
    )

    specifications: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        default=None,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )
class ManufacturerModel(ConfigVersionMixin, Base):
    __tablename__ = "manufacturer_models"

    __table_args__ = (
        UniqueConstraint(
            "manufacturer_id",
            "name",
            name="uq_manufacturer_model_name",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    manufacturer_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "site_manufacturers.id",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    specifications: Mapped[dict | None] = mapped_column(
        JSON,
        nullable=True,
        default=None,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )


class ThermalCameraProfile(Base):
    __tablename__ = "thermal_camera_profiles"
    __table_args__ = (
        UniqueConstraint(
            "manufacturer",
            "model",
            "resolution_width",
            "resolution_height",
            name="uq_thermal_camera_profile",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    manufacturer: Mapped[str] = mapped_column(
        String(150), nullable=False, index=True
    )
    model: Mapped[str] = mapped_column(
        String(150), nullable=False, index=True
    )
    resolution_width: Mapped[int] = mapped_column(
        Integer, nullable=False
    )
    resolution_height: Mapped[int] = mapped_column(
        Integer, nullable=False
    )
    default_emissivity: Mapped[float] = mapped_column(
        Float, nullable=False
    )
    accuracy: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    supported_format: Mapped[str | None] = mapped_column(
        String(150), nullable=True
    )
    description: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    is_approved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now,
        onupdate=utc_now,
    )


# =========================================================
# CONFIG MASTER REGISTRY
# =========================================================

class ConfigMaster(ConfigVersionMixin, Base):
    __tablename__ = "config_master"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    item_name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    item_key: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        unique=True,
        index=True,
    )

    table_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    display_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        index=True,
    )

    description: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        index=True,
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
