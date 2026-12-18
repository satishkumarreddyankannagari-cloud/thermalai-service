from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid, utc_now
from app.models.base import Base


class SiteLayout(Base):
    __tablename__ = "site_layouts"

    __table_args__ = (
        Index("ix_site_layouts_site_active", "site_id", "is_deleted", "is_active"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    site_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("sites.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    layout_type: Mapped[str] = mapped_column(String(30), nullable=False)
    file_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("file_master.id"), nullable=False, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )


class SiteLayoutAssetPin(Base):
    __tablename__ = "site_layout_asset_pins"

    __table_args__ = (
        Index("ix_site_layout_pins_layout_active", "layout_id", "is_deleted"),
        Index("ix_site_layout_pins_asset", "asset_id"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    layout_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("site_layouts.id"), nullable=False
    )
    asset_id: Mapped[UUID] = mapped_column(
        UUIDBinary(), ForeignKey("assets.id"), nullable=False
    )
    # Normalized coordinates (0..1) relative to the original image dimensions.
    x_position: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    y_position: Mapped[float] = mapped_column(Numeric(9, 6), nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )
