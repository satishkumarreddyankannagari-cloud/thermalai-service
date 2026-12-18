from datetime import datetime
from uuid import UUID
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid, utc_now
from app.models.base import Base


class AssetType(Base):
    """
    Master list of asset types available in Thermal AI.
    An asset type can be deactivated without deleting historical assets that reference it.
    """
    __tablename__ = "asset_type"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    type_key: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        unique=True,
        index=True,
    )

    type_name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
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

    dynamic_table_name: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        unique=True,
        index=True,
    )

    field_schema: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON,
        nullable=True,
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

    fields: Mapped[list["AssetTypeFieldMaster"]] = relationship(
        "AssetTypeFieldMaster",
        back_populates="asset_type",
        cascade="all, delete-orphan",
    )

    @property
    def asset_type_name(self) -> str:
        return self.type_name



class AssetTypeStandardField(Base):
    """
    Reusable definitions for common standard fields that can be used across different asset types.
    Mandatory constraint: This table does NOT contain an asset_type column or direct asset-type mapping.
    """
    __tablename__ = "asset_type_standard_fields"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    field_key: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        unique=True,
        index=True,
    )

    field_label: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    field_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    default_value: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    options: Mapped[Any | None] = mapped_column(
        JSON,
        nullable=True,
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

    field_mappings: Mapped[list["AssetTypeFieldMaster"]] = relationship(
        "AssetTypeFieldMaster",
        back_populates="standard_field",
    )


class AssetTypeFieldMaster(Base):
    """
    Defines which fields belong to each asset type.
    Supports both reusable standard fields (referencing standard_field_id)
    and type-specific custom fields (standard_field_id = NULL).
    """
    __tablename__ = "asset_type_field_master"

    __table_args__ = (
        UniqueConstraint(
            "asset_type_id",
            "field_key",
            name="uq_asset_type_field_key",
        ),
        Index(
            "idx_field_master_order",
            "asset_type_id",
            "is_active",
            "display_order",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    asset_type_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("asset_type.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    standard_field_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("asset_type_standard_fields.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    field_key: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    field_label: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    field_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    is_standard: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    is_required: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    display_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    default_value: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    options: Mapped[Any | None] = mapped_column(
        JSON,
        nullable=True,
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

    asset_type: Mapped["AssetType"] = relationship(
        "AssetType",
        back_populates="fields",
        lazy="joined",
    )

    @property
    def asset_type_name(self) -> str | None:
        if self.asset_type is not None:
            return getattr(self.asset_type, "type_name", None)
        return None

    standard_field: Mapped["AssetTypeStandardField | None"] = relationship(
        "AssetTypeStandardField",
        back_populates="field_mappings",
    )
