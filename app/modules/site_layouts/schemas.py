from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


LayoutType = Literal["SITE_MAP", "SLD"]


class SiteLayoutUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    layout_type: LayoutType | None = None
    is_active: bool | None = None


class SiteLayoutResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    site_id: UUID
    name: str
    layout_type: str
    file_id: UUID
    image_url: str
    is_active: bool
    created_by: UUID
    created_at: datetime
    updated_at: datetime


class SiteLayoutPinCreate(BaseModel):
    asset_id: UUID
    x_position: float = Field(ge=0, le=1)
    y_position: float = Field(ge=0, le=1)


class SiteLayoutPinUpdate(BaseModel):
    asset_id: UUID | None = None
    x_position: float | None = Field(default=None, ge=0, le=1)
    y_position: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def validate_non_empty(self):
        if not self.model_fields_set:
            raise ValueError("At least one pin field must be supplied.")
        if "asset_id" in self.model_fields_set and self.asset_id is None:
            raise ValueError("asset_id cannot be null.")
        if "x_position" in self.model_fields_set and self.x_position is None:
            raise ValueError("x_position cannot be null.")
        if "y_position" in self.model_fields_set and self.y_position is None:
            raise ValueError("y_position cannot be null.")
        return self


class SiteLayoutPinResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    layout_id: UUID
    asset_id: UUID
    asset_name: str
    asset_code: str
    asset_type: str
    asset_area: str | None = None
    asset_manufacturer: str | None = None
    asset_model: str | None = None
    asset_criticality: str | None = None
    asset_condition: str | None = None
    asset_health_score: int | None = None
    asset_last_inspection: date | None = None
    x_position: float
    y_position: float
    severity: str = "NO_DATA"
    severity_updated_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class SiteLayoutDetailResponse(SiteLayoutResponse):
    pins: list[SiteLayoutPinResponse] = Field(default_factory=list)


class DeleteResponse(BaseModel):
    message: str
