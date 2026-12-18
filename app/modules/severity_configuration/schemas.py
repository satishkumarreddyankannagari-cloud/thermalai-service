from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


# ---------------------------------------------------------
# COMMON TYPES
# ---------------------------------------------------------

ConfigurationStatus = Literal["INACTIVE", "ACTIVE"]

# Values are validated dynamically against database options.
MeasurementType = str
ComparisonMethod = str
MeasurementUnit = str


# ---------------------------------------------------------
# CONFIGURATION STATUS
# ---------------------------------------------------------

class SeverityConfigurationStatusUpdate(BaseModel):
    status: ConfigurationStatus


# ---------------------------------------------------------
# API RESPONSES
# ---------------------------------------------------------

class APIMessageResponse(BaseModel):
    success: bool = True
    message: str


class APIErrorDetail(BaseModel):
    code: str
    details: list[dict[str, str]] = Field(
        default_factory=list
    )


# ---------------------------------------------------------
# CLASSIFICATION SCHEME
# ---------------------------------------------------------

class ClassificationSchemeCreate(BaseModel):
    value: str = Field(
        ...,
        min_length=1,
        max_length=100,
    )
    description: str | None = Field(
        default=None,
        max_length=255,
    )

    @model_validator(mode="after")
    def validate_scheme(self):
        if not self.value.strip():
            raise ValueError(
                "Classification scheme cannot be blank"
            )
        return self


class ClassificationSchemeResponse(BaseModel):
    id: UUID
    value: str
    description: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------
# SEVERITY BAND
# ---------------------------------------------------------

class SeverityBandCreate(BaseModel):
    priority: int = Field(..., ge=1)
    severity: str = Field(
        ...,
        min_length=1,
        max_length=50,
    )
    min_value: float = Field(..., ge=0)
    max_value: float | None = Field(
        default=None,
        gt=0,
    )
    action: str = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_band(self):
        if not self.severity.strip():
            raise ValueError(
                "Severity cannot be blank"
            )

        if not self.action.strip():
            raise ValueError(
                "Action cannot be blank"
            )

        if (
            self.max_value is not None
            and self.max_value <= self.min_value
        ):
            raise ValueError(
                "max_value must be greater than min_value"
            )

        return self


def validate_severity_bands(
    bands: list[SeverityBandCreate],
) -> None:
    if not bands:
        raise ValueError(
            "At least one severity band is required"
        )

    priorities = [
        band.priority for band in bands
    ]

    severities = [
        band.severity.strip().upper()
        for band in bands
    ]

    if len(priorities) != len(set(priorities)):
        raise ValueError(
            "Band priorities must be unique"
        )

    if len(severities) != len(set(severities)):
        raise ValueError(
            "Severity labels must be unique"
        )

    ordered = sorted(
        bands,
        key=lambda band: band.min_value,
    )

    for index, band in enumerate(ordered):
        if (
            band.max_value is None
            and index != len(ordered) - 1
        ):
            raise ValueError(
                "A band without a maximum must be the final range"
            )

        if index == 0:
            continue

        previous = ordered[index - 1]

        if previous.max_value is None:
            raise ValueError(
                "No band can follow an open-ended range"
            )

        if band.min_value < previous.max_value:
            raise ValueError(
                "Severity ranges must not overlap"
            )


# ---------------------------------------------------------
# CREATE SEVERITY CONFIGURATION
# ---------------------------------------------------------

class SeverityConfigurationCreate(BaseModel):
    name: str = Field(
        ...,
        min_length=1,
        max_length=150,
    )

    classification_scheme: str = Field(
        ...,
        min_length=1,
        max_length=50,
    )

    edition: str | None = Field(
        default=None,
        max_length=100,
    )

    equipment_category: str = Field(
        ...,
        min_length=1,
        max_length=100,
    )

    measurement_type: MeasurementType
    comparison_method: ComparisonMethod
    unit: MeasurementUnit

    client_id: UUID | None = None

    severity_bands: list[SeverityBandCreate] = Field(
        ...,
        min_length=1,
    )

    @model_validator(mode="after")
    def validate_configuration(self):
        required_text_fields = (
            "name",
            "classification_scheme",
            "equipment_category",
            "measurement_type",
            "comparison_method",
            "unit",
        )

        for field_name in required_text_fields:
            value = getattr(self, field_name)

            if not value.strip():
                raise ValueError(
                    f"{field_name} cannot be blank"
                )

        validate_severity_bands(
            self.severity_bands
        )

        return self


# ---------------------------------------------------------
# UPDATE SEVERITY CONFIGURATION
# ---------------------------------------------------------

class SeverityConfigurationUpdate(BaseModel):
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=150,
    )

    classification_scheme: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
    )

    edition: str | None = Field(
        default=None,
        max_length=100,
    )

    equipment_category: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )

    measurement_type: MeasurementType | None = None
    comparison_method: ComparisonMethod | None = None
    unit: MeasurementUnit | None = None

    client_id: UUID | None = None

    severity_bands: list[SeverityBandCreate] | None = Field(
        default=None,
        min_length=1,
    )

    @model_validator(mode="after")
    def validate_update(self):
        text_fields = (
            "name",
            "classification_scheme",
            "equipment_category",
            "measurement_type",
            "comparison_method",
            "unit",
        )

        for field_name in text_fields:
            value = getattr(self, field_name)

            if value is not None and not value.strip():
                raise ValueError(
                    f"{field_name} cannot be blank"
                )

        if self.severity_bands is not None:
            validate_severity_bands(
                self.severity_bands
            )

        return self


# ---------------------------------------------------------
# SEVERITY BAND RESPONSE
# ---------------------------------------------------------

class SeverityBandResponse(BaseModel):
    id: UUID
    configuration_id: UUID
    priority: int
    severity: str
    min_value: float
    max_value: float | None
    action: str

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------
# SEVERITY CONFIGURATION RESPONSE
# ---------------------------------------------------------

class SeverityConfigurationResponse(BaseModel):
    id: UUID
    name: str
    classification_scheme: str
    edition: str | None
    equipment_category: str

    measurement_type: str
    comparison_method: str
    unit: str

    client_id: UUID | None
    status: ConfigurationStatus

    created_at: datetime
    updated_at: datetime

    severity_bands: list[SeverityBandResponse]

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------
# SEVERITY CONFIGURATION LIST ITEM
# ---------------------------------------------------------

class SeverityConfigurationListItem(BaseModel):
    id: UUID
    name: str
    classification_scheme: str
    equipment_category: str
    measurement_type: str
    status: ConfigurationStatus
    severity_band_count: int

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------
# PAGINATION
# ---------------------------------------------------------

class PaginationResponse(BaseModel):
    page: int
    page_size: int
    total: int


class SeverityConfigurationListResponse(BaseModel):
    data: list[SeverityConfigurationListItem]
    pagination: PaginationResponse


# ---------------------------------------------------------
# SUMMARY
# ---------------------------------------------------------

class SeverityConfigurationSummaryResponse(BaseModel):
    total_configurations: int
    inactive_configurations: int
    active_configurations: int


# ---------------------------------------------------------
# CREATE / UPDATE RESPONSE
# ---------------------------------------------------------

class SeverityConfigurationWriteResponse(BaseModel):
    success: bool = True
    message: str
    data: SeverityConfigurationResponse