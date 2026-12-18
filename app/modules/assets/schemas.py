from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.common.utils import validate_timezone
from app.modules.inspections.schemas import AdminReportListItem


class AssetCustomField(BaseModel):
    field_key: str = Field(
        ..., min_length=1, max_length=100, description="Custom field programmatic key"
    )
    field_label: str = Field(
        ..., min_length=1, max_length=150, description="Human-readable label"
    )
    field_type: str = Field(
        default="string",
        max_length=50,
        description="Field type: string, integer, number, boolean, date, select",
    )
    value: Any = None
    description: str | None = None
    options: Any | None = None


class AssetCreate(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field(
        ...,
        min_length=1,
        max_length=150,
        description="Name of the asset",
    )

    asset_type_id: UUID = Field(
        ...,
        description="Authoritative UUID of the configured Asset Type",
    )

    manufacturer_id: UUID | None = Field(
        default=None,
        description="UUID of the selected SiteManufacturer",
    )

    manufacturer: str | None = Field(
        default=None,
        max_length=150,
        description="Name of the manufacturer (for backward compatibility)",
    )

    model_id: UUID | None = Field(
        default=None,
        description="UUID of the selected ManufacturerModel",
    )

    model: str | None = Field(
        default=None,
        max_length=150,
        description="Name of the model (for backward compatibility)",
    )

    standard_fields: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Dynamic standard field values configured for this Asset Type "
            "(e.g. {'rated_voltage': 11000})"
        ),
    )

    additional_fields: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Dynamic per-asset additional fields with complete metadata "
            "(e.g. {'cooling_type': {'label': 'Cooling Type', 'type': 'select', "
            "'value': 'ONAN', 'options': ['ONAN', 'ONAF']}})"
        ),
    )

    criticality: str | None = Field(
        default=None,
        max_length=50,
        description=(
            "Priority value selected from Priority Configuration "
            "(for example Critical, High, Medium, Low)"
        ),
    )

    timezone: str = Field(
        default="UTC",
        max_length=100,
        description="IANA timezone, for example Asia/Kolkata",
    )

    @field_validator("timezone")
    @classmethod
    def validate_asset_timezone(cls, value: str) -> str:
        return validate_timezone(value)


class AssetUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=150,
        description="Name of the asset",
    )

    manufacturer_id: UUID | None = Field(
        default=None,
        description="UUID of the selected SiteManufacturer",
    )

    manufacturer: str | None = Field(
        default=None,
        max_length=150,
        description="Name of the manufacturer",
    )

    model_id: UUID | None = Field(
        default=None,
        description="UUID of the selected ManufacturerModel",
    )

    equipment_category_id: UUID | None = Field(
        default=None,
        description="UUID of the equipment category; must match the asset type's configured category",
    )

    model: str | None = Field(
        default=None,
        max_length=150,
        description="Name of the model",
    )

    standard_fields: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Dynamic standard field values to update in the Asset Type dynamic table "
            "(e.g. {'rated_voltage': 11000})"
        ),
    )

    additional_fields: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Dynamic per-asset additional fields to update with complete metadata"
        ),
    )

    criticality: str | None = Field(
        default=None,
        max_length=50,
        description="Priority value selected from Priority Configuration",
    )

    timezone: str | None = Field(
        default=None,
        max_length=100,
        description="IANA timezone, for example Asia/Kolkata",
    )

    @field_validator("timezone")
    @classmethod
    def validate_asset_timezone(
        cls,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None

        return validate_timezone(value)


class AssetStatusUpdate(BaseModel):
    """Status-only PATCH payload. Soft deletion is handled separately."""

    model_config = ConfigDict(extra="forbid")

    is_active: bool = Field(
        ...,
        description="Set true to activate the asset or false to deactivate it.",
    )


class AssetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    site_id: UUID | None = None
    site_name: str | None = None

    name: str
    code: str
    asset_type: str
    asset_type_id: UUID | None = None
    asset_type_name: str | None = None
    equipment_category: str | None = None
    equipment_category_id: UUID | None = None
    manufacturer_id: UUID | None = None
    manufacturer: str | None = None
    manufacturer_name: str | None = None
    model_id: UUID | None = None
    model: str | None = None
    model_name: str | None = None
    criticality: str | None = None
    standard_fields: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Configured dynamic standard field values returned from the Asset Type's "
            "physical dynamic table"
        ),
    )
    additional_fields: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Per-asset additional fields preserving complete metadata "
            "(label, type, value, options)"
        ),
    )

    timezone: str | None = "UTC"
    file_id: UUID | None = None
    upload_status: str | None = None
    error: str | None = None

    is_active: bool
    is_deleted: bool
    deleted_at: datetime | None = None

    created_at: datetime
    updated_at: datetime


class PaginatedAssetResponse(BaseModel):
    items: list[AssetResponse]
    total_count: int
    current_page: int
    page_size: int
    total_pages: int


class GeneratedCodeResponse(BaseModel):
    code: str
    prefix: str


class DeleteAssetResponse(BaseModel):
    message: str

class BulkImportError(BaseModel):
    row: int
    field: str
    message: str


class BulkImportAcceptedResponse(BaseModel):
    success: bool = True
    message: str
    file_id: UUID
    file_name: str
    total_rows: int
    status: str = "INPROGRESS"


class BulkImportStatusResponse(BaseModel):
    file_id: UUID
    file_name: str
    status: str
    total_rows: int
    processed_rows: int
    success_count: int
    error_count: int
    inprogress_count: int
    new_count: int
    progress_percent: float

class BulkImportFileResponse(BaseModel):
    file_id: UUID
    file_name: str
    uploaded_at: datetime
    total_rows: int
    success_count: int
    error_count: int
    inprogress_count: int
    new_count: int = 0
    status: str = "INPROGRESS"

class BulkImportAssetItem(BaseModel):
    row_number: int
    asset_id: UUID | None = None
    upload_status: str  # "SUCCESS" | "ERROR" | "INPROGRESS"
    error: str | None = None

    tag: str
    name: str
    type: str
    site_id: UUID | None = None
    area: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    commissioned_on: date | None = None
    rating_kva: str | None = None
    criticality: str | None = None
    voltage: str | None = None
    current: str | None = None
    load_percent: int | None = None

    model_config = {"from_attributes": True}


class BulkImportDetailsResponse(BaseModel):
    file_id: UUID
    file_name: str
    status: str
    total_rows: int
    success_count: int
    error_count: int
    inprogress_count: int
    assets: list[BulkImportAssetItem]

class AssetReportFinding(BaseModel):
    panel_index: int
    failure_mode: str | None = None
    severity: str | None = None
    max_temp: float | None = None
    review_decision: str | None = None
    recommendation: str | None = None


class AssetReportItem(AdminReportListItem):
    findings: list[AssetReportFinding] = Field(default_factory=list)


class AssetReportListResponse(BaseModel):
    reports: list[AssetReportItem]
    total: int


class AssetPhotoResponse(BaseModel):
    id: UUID
    file_name: str
    mime_type: str | None = None
    file_size: int
    uploaded_by: UUID
    uploaded_at: datetime
    content_url: str
    is_cover: bool = False
