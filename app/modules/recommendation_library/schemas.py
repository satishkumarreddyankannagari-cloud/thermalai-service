from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.recommendation_library.templating import validate_placeholders


class RecommendationLibraryCreate(BaseModel):
    application_type_id: UUID
    defect_class_id: UUID
    severity: str = Field(..., min_length=1, max_length=100)
    customer_id: UUID | None = None
    title: str = Field(..., min_length=2, max_length=200)
    recommendation_text: str = Field(..., min_length=5, max_length=10000)
    is_default: bool = False
    is_active: bool = True

    @field_validator("severity", "title", "recommendation_text")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field cannot be empty")
        return value

    @field_validator("recommendation_text")
    @classmethod
    def validate_template_placeholders(cls, value: str) -> str:
        validate_placeholders(value)
        return value


class RecommendationLibraryUpdate(RecommendationLibraryCreate):
    """Full replacement payload; changes are recorded as a new version."""


class RecommendationLibraryStatusUpdate(BaseModel):
    is_active: bool


class RecommendationLibraryResponse(BaseModel):
    id: UUID
    application_type_id: UUID
    application_type: str
    defect_class_id: UUID
    defect_class_ai_key: str
    defect_class_label: str
    severity: str
    customer_id: UUID | None = None
    customer_name: str | None = None
    title: str
    recommendation_text: str
    placeholders: list[str]
    is_default: bool
    is_active: bool
    is_deleted: bool = False
    version: int
    created_by: UUID | None = None
    updated_by: UUID | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class RecommendationLibraryDeleteResponse(BaseModel):
    id: UUID
    message: str
    is_deleted: bool
    deleted_at: datetime


class RecommendationOptionResponse(BaseModel):
    id: UUID
    title: str
    recommendation_text: str
    placeholders: list[str]
    is_default: bool
    version: int
    customer_id: UUID | None = None


class ResolvedRecommendationOptionResponse(RecommendationOptionResponse):
    resolved_text: str
    missing_placeholders: list[str]
    is_ready: bool


class RecommendationPlaceholderResponse(BaseModel):
    key: str
    label: str
    description: str


class ApplicationDefectClassResponse(BaseModel):
    id: UUID
    ai_key: str
    display_label: str
    default_severity: str
    sort_order: int
    is_active: bool
    is_recommendable: bool


class RecommendationLibraryListResponse(BaseModel):
    items: list[RecommendationLibraryResponse]
    total: int
    skip: int
    limit: int
