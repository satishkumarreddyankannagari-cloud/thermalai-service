from datetime import datetime
from typing import Any
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


from typing import Literal
from pydantic import model_validator


# =========================================================
# TICKET STATUS CATEGORY
# =========================================================

class TicketStatusCategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=50)
    description: str = Field(default="", max_length=255)
    sort_order: int | None = Field(default=None, ge=0)


class TicketStatusCategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None


class TicketStatusCategoryResponse(BaseModel):
    id: UUID
    name: str
    description: str
    sort_order: int
    is_active: bool
    version: int
    created_at: datetime
    updated_at: datetime


# =========================================================
# STATUS
# — category_id is now a FK; `category` is the name string
#   returned via the joined relationship for convenience.
# =========================================================

class TicketStatusCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    category_id: UUID
    is_initial: bool = False
    is_terminal: bool = False
    sort_order: int | None = Field(default=None, ge=0)


class TicketStatusUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    category_id: UUID | None = None
    is_initial: bool | None = None
    is_terminal: bool | None = None
    sort_order: int | None = Field(default=None, ge=0)


class TicketStatusResponse(BaseModel):
    id: UUID
    name: str
    category_id: UUID
    category: str          # the category name, e.g. "OPEN"
    is_initial: bool
    is_terminal: bool
    sort_order: int
    version: int
    is_active: bool
    created_at: datetime
    updated_at: datetime | None


# =========================================================
# STATUS TRANSITIONS
# =========================================================

class AllowedNextStatusesUpdate(BaseModel):
    """Replace all allowed next statuses for a source status."""
    allowed_next_status_ids: list[UUID]


class AllowedNextStatusResponse(BaseModel):
    id: UUID
    name: str
    category: str


class TicketStatusTransitionCreate(BaseModel):
    """Create one transition: { "to_status_id": "UUID" }"""
    to_status_id: UUID


class TicketStatusTransitionResponse(BaseModel):
    transition_id: UUID
    from_status_id: UUID
    from_status: str
    to_status_id: UUID
    to_status: str


# =========================================================
# TRANSITION ROLES
# =========================================================

class TransitionRoleCreate(BaseModel):
    """Assign one role: { "role_id": "UUID" }"""
    role_id: UUID


class TransitionRoleResponse(BaseModel):
    id: UUID
    transition_id: UUID
    role_id: UUID
    created_at: datetime


class TransitionRolesUpdate(BaseModel):
    """Replace all roles on a transition: { "role_ids": [...] }"""
    role_ids: list[UUID]


# =========================================================
# COMPLETE WORKFLOW
# =========================================================

class WorkflowStatusResponse(BaseModel):
    id: UUID
    name: str
    category_id: UUID
    category: str
    is_initial: bool
    is_terminal: bool
    allowed_next_statuses: list[AllowedNextStatusResponse]


# =========================================================
# DROPDOWN OPTIONS
# =========================================================

class DropdownOptionCreate(BaseModel):
    value: str = Field(
        ...,
        min_length=1,
        max_length=100,
    )

    description: str = Field(
        ...,
        min_length=1,
        max_length=255,
    )
    sort_order: int = Field(..., ge=1)

    # Optional — only set when dropdown_key = "application_type"
    # ai_service_key → "solar" | "electric" | "transformer" | null
    # allowed_image_types accepts CSV or a JSON array encoded as a string.
    ai_service_key: str | None = Field(default=None, max_length=50)
    allowed_image_types: str | None = Field(default=None, max_length=100)


class DropdownOptionUpdate(BaseModel):
    value: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )

    description: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
    )
    sort_order: int | None = Field(default=None, ge=1)

    is_active: bool | None = None

    # Optional — only relevant for application_type dropdown
    ai_service_key: str | None = Field(default=None, max_length=50)
    allowed_image_types: str | None = Field(default=None, max_length=100)


class DropdownOptionResponse(BaseModel):
    id: UUID
    value: str
    description: str
    sort_order: int
    is_active: bool
    ai_service_key: str | None = None
    allowed_image_types: str | None = None
    version: int
    created_at: datetime
    updated_at: datetime


class DropdownOptionDeleteResponse(BaseModel):
    message: str

# =========================================================
# SITE MANUFACTURER SCHEMAS
# =========================================================

class SiteManufacturerCreate(BaseModel):
    site_id: UUID | None = None
    asset_id: UUID | None = None
    specifications: dict | None = None
    name: str = Field(
        ...,
        min_length=1,
        max_length=150,
    )


class SiteManufacturerUpdate(BaseModel):
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=150,
    )
    is_active: bool | None = None
    asset_id: UUID | None = None
    specifications: dict | None = None


class SiteManufacturerResponse(BaseModel):
    id: UUID
    site_id: UUID | None = None
    site_name: str | None = None
    name: str
    asset_id: UUID | None = None
    asset_name: str | None = None
    specifications: dict | None = None
    is_active: bool
    version: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(
        from_attributes=True,
    )


# =========================================================
# MANUFACTURER MODEL SCHEMAS
# =========================================================

class ManufacturerModelCreate(BaseModel):
    manufacturer_id: UUID
    name: str = Field(
        ...,
        min_length=1,
        max_length=150,
    )
    specifications: dict | None = None


class ManufacturerModelUpdate(BaseModel):
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=150,
    )
    specifications: dict | None = None
    is_active: bool | None = None


class ManufacturerModelResponse(BaseModel):
    id: UUID
    manufacturer_id: UUID
    manufacturer_name: str
    name: str
    specifications: dict | None = None
    is_active: bool
    version: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(
        from_attributes=True,
    )

DISALLOWED_FORMAT_EXTENSIONS = {
    "exe", "bat", "cmd", "sh", "bin", "msi", "dll", "so", "dylib", "elf", "com",
    "scr", "vbs", "ps1", "app", "jar", "war", "py", "js", "html", "htm", "php",
    "pdf", "mp4", "avi", "mov", "mkv", "zip", "tar", "gz", "7z", "rar",
}


def _validate_accuracy_value(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        if v <= 0:
            raise ValueError("Accuracy must be greater than zero")
        return f"±{v}°C or ±{v}%"
    if isinstance(v, str):
        s = v.strip()
        if not s:
            raise ValueError("Accuracy cannot be empty")
        if s.startswith("-") and not (s.startswith("-/+") or s.startswith("±")):
            raise ValueError("Accuracy cannot be negative")
        return s
    raise ValueError("Invalid accuracy format")


def _validate_format_value(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, list):
        items = [str(x).strip() for x in v if str(x).strip()]
        if not items:
            raise ValueError("Supported format/adapter cannot be empty")
        v = ", ".join(items)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            raise ValueError("Supported format/adapter cannot be empty")
        import re
        tokens = [t.lower() for t in re.split(r"[,/;\s]+", s) if t]
        for t in tokens:
            ext = t.lstrip(".").split(".")[-1]
            if t in DISALLOWED_FORMAT_EXTENSIONS or ext in DISALLOWED_FORMAT_EXTENSIONS:
                raise ValueError(f"Unsupported format or adapter: '{t}'")
        return s
    raise ValueError("Invalid supported format/adapter format")


class ThermalCameraProfileCreate(BaseModel):
    manufacturer: str = Field(..., min_length=1, max_length=150)
    model: str = Field(..., min_length=1, max_length=150)
    resolution_width: int = Field(..., gt=0)
    resolution_height: int = Field(..., gt=0)
    default_emissivity: float = Field(..., gt=0, le=1)
    accuracy: str | None = Field(default=None, max_length=100)
    supported_format: str | None = Field(default=None, max_length=150)
    supported_formats: str | list[str] | None = Field(default=None)
    description: str | None = Field(default=None, max_length=255)
    is_approved: bool = Field(default=True)

    @field_validator("accuracy", mode="before")
    @classmethod
    def validate_accuracy(cls, v: Any) -> str | None:
        return _validate_accuracy_value(v)

    @field_validator("supported_format", mode="before")
    @classmethod
    def validate_supported_format(cls, v: Any) -> str | None:
        return _validate_format_value(v)

    @model_validator(mode="after")
    def sync_supported_formats(self) -> "ThermalCameraProfileCreate":
        if self.supported_formats is not None and not self.supported_format:
            self.supported_format = _validate_format_value(self.supported_formats)
        return self


class ThermalCameraProfileUpdate(BaseModel):
    manufacturer: str | None = Field(default=None, min_length=1, max_length=150)
    model: str | None = Field(default=None, min_length=1, max_length=150)
    resolution_width: int | None = Field(default=None, gt=0)
    resolution_height: int | None = Field(default=None, gt=0)
    default_emissivity: float | None = Field(default=None, gt=0, le=1)
    accuracy: str | None = Field(default=None, max_length=100)
    supported_format: str | None = Field(default=None, max_length=150)
    supported_formats: str | list[str] | None = Field(default=None)
    description: str | None = Field(default=None, max_length=255)
    is_active: bool | None = Field(default=None)
    is_approved: bool | None = Field(default=None)

    @field_validator("accuracy", mode="before")
    @classmethod
    def validate_accuracy(cls, v: Any) -> str | None:
        return _validate_accuracy_value(v)

    @field_validator("supported_format", mode="before")
    @classmethod
    def validate_supported_format(cls, v: Any) -> str | None:
        return _validate_format_value(v)

    @model_validator(mode="after")
    def sync_supported_formats(self) -> "ThermalCameraProfileUpdate":
        if self.supported_formats is not None and not self.supported_format:
            self.supported_format = _validate_format_value(self.supported_formats)
        return self


class ThermalCameraProfileStatusUpdate(BaseModel):
    is_active: bool = Field(...)


class ThermalCameraProfileApprovalUpdate(BaseModel):
    is_approved: bool = Field(...)


class ThermalCameraProfileResponse(BaseModel):
    id: UUID
    manufacturer: str
    model: str
    display_name: str | None = None
    resolution_width: int
    resolution_height: int
    default_emissivity: float
    accuracy: str | None = None
    supported_format: str | None = None
    supported_formats: str | None = None
    description: str | None
    is_active: bool
    is_approved: bool
    is_default: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def populate_computed_fields(self) -> "ThermalCameraProfileResponse":
        if self.supported_format and not self.supported_formats:
            self.supported_formats = self.supported_format
        if not self.display_name and self.manufacturer and self.model:
            self.display_name = f"{self.manufacturer} - {self.model}"
        return self



class ThermalCameraProfileDeleteResponse(BaseModel):
    success: bool
    message: str


class GlobalDefaultCameraResponse(BaseModel):
    is_configured: bool
    profile: ThermalCameraProfileResponse | None = None
    message: str

class GPSMetadata(BaseModel):
    latitude: float | None = Field(
        default=None, ge=-90, le=90
    )
    longitude: float | None = Field(
        default=None, ge=-180, le=180
    )
    altitude: float | None = None

    @model_validator(mode="after")
    def validate_coordinates(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError(
                "Latitude and longitude must be provided together"
            )
        return self


class CameraMetadataValidationRequest(BaseModel):
    camera_model: str | None = Field(default=None, max_length=150)
    camera_manufacturer: str | None = Field(default=None, max_length=150)
    resolution_width: int | None = Field(default=None, gt=0)
    resolution_height: int | None = Field(default=None, gt=0)
    selected_camera_id: UUID | None = None
    embedded_emissivity: float | None = Field(default=None, gt=0, le=1)
    reflected_temperature: float | None = None
    distance: float | None = None
    ambient_temperature: float | None = None
    humidity: float | None = None
    timestamp: datetime | None = None
    gps: GPSMetadata | None = None


class CameraMetadataValidationResponse(BaseModel):
    is_valid: bool
    status: str
    matched_profile: ThermalCameraProfileResponse | None = None
    validation_messages: list[str] = Field(default_factory=list)
    extracted_metadata: dict[str, Any] = Field(default_factory=dict)
    effective_emissivity: float | None = None
    is_default_camera_applied: bool = False


# =========================================================
# CONFIG MASTER SCHEMAS
# =========================================================

class ConfigMasterResponse(BaseModel):
    id: UUID
    item_name: str
    item_key: str
    table_name: str
    display_order: int
    description: str | None = None
    is_active: bool
    version: int = 1
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class ConfigMasterListResponse(BaseModel):
    items: list[ConfigMasterResponse]
    total: int


class ConfigValueItem(BaseModel):
    id: UUID
    key: str
    label: str
    description: str | None = None
    sort_order: int | None = None
    is_active: bool
    extra: dict[str, Any] | None = None

    class Config:
        from_attributes = True


class ConfigValuesResponse(BaseModel):
    item_key: str
    item_name: str
    table_name: str
    total: int
    items: list[ConfigValueItem]
