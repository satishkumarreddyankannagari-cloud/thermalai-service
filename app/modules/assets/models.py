from datetime import date, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid, utc_now
from app.models.base import Base

if TYPE_CHECKING:
    from app.modules.assets_configuration.models import AssetType
    from app.modules.configuration.models import ManufacturerModel, SiteManufacturer
    from app.modules.sites.models import Site


class Asset(Base):
    __tablename__ = "assets"

    __table_args__ = (
        # Asset codes are unique across the entire application, not per site/client.
        UniqueConstraint("code", name="uq_assets_code"),
        # Retain the composite lookup index for site-scoped asset listings.
        Index("ix_assets_site_code", "site_id", "code"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    site_id: Mapped[UUID] = mapped_column(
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

    code: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    asset_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    asset_type_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "asset_type.id",
            ondelete="SET NULL",
            onupdate="CASCADE",
        ),
        nullable=True,
        index=True,
    )

    equipment_category: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        index=True,
    )

    equipment_category_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        nullable=True,
        index=True,
    )

    additional_fields: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    area: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    manufacturer_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "site_manufacturers.id",
            ondelete="SET NULL",
            onupdate="CASCADE",
        ),
        nullable=True,
        index=True,
    )

    model_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey(
            "manufacturer_models.id",
            ondelete="SET NULL",
            onupdate="CASCADE",
        ),
        nullable=True,
        index=True,
    )

    manufacturer: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    model: Mapped[str | None] = mapped_column(
        String(150),
        nullable=True,
    )

    commissioned_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )

    rating: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    criticality: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    condition: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )
    voltage: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    current: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    load: Mapped[int | None] = mapped_column(
        nullable=True,
    )

    health_score: Mapped[int | None] = mapped_column(
        nullable=True,
    )

    last_inspection: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    timezone: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="UTC",
    )
    file_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("file_master.id"),
        nullable=True,
        index=True,
    )

    upload_status: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
        index=True,
    )

    error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # Activation is independent from soft deletion.
    # Inactive assets remain available for reactivation; deleted assets do not.
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        index=True,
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

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    site: Mapped["Site"] = relationship(
        "Site",
        back_populates="assets",
    )

    dynamic_asset_type: Mapped["AssetType | None"] = relationship(
        "AssetType",
        foreign_keys=[asset_type_id],
        lazy="joined",
    )

    site_manufacturer: Mapped["SiteManufacturer | None"] = relationship(
        "SiteManufacturer",
        foreign_keys=[manufacturer_id],
        lazy="select",
    )

    manufacturer_model: Mapped["ManufacturerModel | None"] = relationship(
        "ManufacturerModel",
        foreign_keys=[model_id],
        lazy="select",
    )

    @property
    def asset_type_name(self) -> str | None:
        if self.dynamic_asset_type and self.dynamic_asset_type.type_name:
            return self.dynamic_asset_type.type_name
        return self.asset_type if self.asset_type else None

class AssetBulkImportJob(Base):
    __tablename__ = "asset_bulk_import_jobs"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("file_master.id"),
        primary_key=True,
    )

    total_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    processed_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    success_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    error_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="PENDING"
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
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
