from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.common.utils import validate_timezone


class SiteCoordinates(BaseModel):
    latitude: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    longitude: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_coordinate_pair(self):
        supplied = self.model_fields_set & {"latitude", "longitude"}
        if len(supplied) == 1 or (self.latitude is None) != (self.longitude is None):
            raise ValueError("Supply both latitude and longitude, or clear both.")
        return self


class SiteCreate(SiteCoordinates):
    name: str = Field(
        ...,
        min_length=1,
        max_length=150,
    )

    code: str = Field(
        ...,
        min_length=1,
        max_length=100,
    )

    address: str | None = None

    city: str | None = Field(
        default=None,
        max_length=100,
    )

    state: str | None = Field(
        default=None,
        max_length=100,
    )

    country: str | None = Field(
        default=None,
        max_length=100,
    )

    postal_code: str | None = Field(
        default=None,
        max_length=20,
    )

    timezone: str = Field(
        default="UTC",
        max_length=100,
        description="IANA timezone, for example Asia/Kolkata",
    )

    @field_validator("timezone")
    @classmethod
    def validate_site_timezone(cls, value: str) -> str:
        return validate_timezone(value)


class SiteUpdate(SiteCoordinates):
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=150,
    )

    code: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )

    address: str | None = None

    city: str | None = Field(
        default=None,
        max_length=100,
    )

    state: str | None = Field(
        default=None,
        max_length=100,
    )

    country: str | None = Field(
        default=None,
        max_length=100,
    )

    postal_code: str | None = Field(
        default=None,
        max_length=20,
    )

    timezone: str | None = Field(
        default=None,
        max_length=100,
        description="IANA timezone, for example Asia/Kolkata",
    )

    @field_validator("timezone")
    @classmethod
    def validate_site_timezone(
        cls,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None

        return validate_timezone(value)


class SiteResponse(BaseModel):
    id: UUID
    client_id: UUID

    name: str
    code: str

    address: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None
    postal_code: str | None = None

    timezone: str
    latitude: float | None = None
    longitude: float | None = None

    is_deleted: bool
    deleted_at: datetime | None = None

    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True,
    }
class SiteOptionResponse(BaseModel):
    id: UUID
    name: str
class DeleteSiteResponse(BaseModel):
    message: str

class GlobalAssetResponse(BaseModel):
    id: UUID
    name: str
    code: str
    asset_type: str
    criticality: str | None = None

    model_config = {
        "from_attributes": True,
    }


class GlobalSiteResponse(BaseModel):
    id: UUID
    client_id: UUID
    name: str
    code: str

    address: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None

    asset_count: int
    assets: list[GlobalAssetResponse]

    model_config = {
        "from_attributes": True,
    }


class GlobalClientSitesResponse(BaseModel):
    client_id: UUID
    client_name: str
    service_model: str

    site_count: int
    asset_count: int

    sites: list[GlobalSiteResponse]

    model_config = {
        "from_attributes": True,
    }