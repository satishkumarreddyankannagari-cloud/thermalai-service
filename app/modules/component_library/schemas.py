from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]


def normalize_label(value: str) -> str:
    return value.strip().lower()


class ComponentFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    parent_component_id: UUID | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] = ""
    is_active: bool = True
    ai_labels: list[Label] = Field(default_factory=list, max_length=100)

    @field_validator("ai_labels")
    @classmethod
    def labels_unique(cls, values: list[str]) -> list[str]:
        normalized = [normalize_label(value) for value in values]
        if any(len(value) > 150 for value in normalized):
            raise ValueError("Normalized AI label exceeds 150 characters")
        if len(normalized) != len(set(normalized)):
            raise ValueError("Duplicate AI labels are not allowed")
        return normalized

    @field_validator("name")
    @classmethod
    def name_key_length(cls, value: str) -> str:
        if len(value.casefold()) > 200:
            raise ValueError("Normalized name exceeds 200 characters")
        return value


class ComponentCreate(ComponentFields):
    taxonomy_code: Code


class ComponentUpdate(ComponentFields):
    # PUT replaces editable fields. Taxonomy code and application are immutable.
    parent_component_id: UUID | None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)]
    is_active: bool
    ai_labels: list[Label] = Field(max_length=100)


class ComponentStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_active: bool


class ComponentResponse(ComponentCreate):
    id: UUID
    application_type_id: UUID
    created_at: datetime
    updated_at: datetime


class ApplicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    value: str
    is_active: bool
    ai_service_key: str | None = None


class ResolutionResponse(BaseModel):
    status: Literal["MAPPED", "UNMAPPED", "NO_LABEL", "APPLICATION_INACTIVE"]
    component: ComponentResponse | None = None


class ComponentListItem(ComponentResponse):
    parent_name: str | None = None


class ComponentPage(BaseModel):
    items: list[ComponentListItem]
    total: int
    page: int
    page_size: int
    total_pages: int


class ComponentParentOption(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    application_type_id: UUID
    parent_component_id: UUID | None
    name: str
    taxonomy_code: str
    is_active: bool
