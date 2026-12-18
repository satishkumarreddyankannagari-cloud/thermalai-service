from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StandardsProfileFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=150)
    standard_identifier: str = Field(min_length=1, max_length=80)
    standard_edition: str = Field(min_length=1, max_length=30)
    standard_locator: str | None = Field(default=None, min_length=1, max_length=80)
    effective_from: date


class StandardsProfileCreate(StandardsProfileFields):
    severity_profile_id: UUID
    refresh_rules: bool = False


class StandardsProfileUpdate(StandardsProfileFields):
    expected_edit_number: int = Field(ge=1)
    refresh_rules: bool = False


class StandardsProfileApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_edit_number: int = Field(ge=1)


class StandardsProfileSummary(StandardsProfileFields):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    severity_profile_id: UUID
    version_number: int
    edit_number: int
    supersedes_id: UUID | None
    copied_from_id: UUID | None
    approved_by: UUID | None
    approved_by_name: str | None = None
    approved_at: datetime | None
    discarded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class StandardsProfileResponse(StandardsProfileSummary):
    rules: dict

class StandardsVersionListItem(StandardsProfileSummary):
    status: Literal["DRAFT", "SCHEDULED", "EFFECTIVE", "SUPERSEDED", "DISCARDED"]
    discarded_by_name: str | None = None


class StandardsProfileGroup(BaseModel):
    severity_profile_id: UUID
    severity_profile_name: str
    effective: StandardsVersionListItem | None = None
    draft: StandardsVersionListItem | None = None
    scheduled: list[StandardsVersionListItem] = Field(default_factory=list)

class StandardsProfilePage(BaseModel):
    items: list[StandardsProfileGroup]
    total: int


class StandardsProfileRestore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    effective_from: date


class StandardsProfileRestoreIntoDraft(StandardsProfileRestore):
    expected_edit_number: int = Field(ge=1)


class StandardsProfileChange(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    edit_number: int = Field(validation_alias="version_number")
    operation: str
    changed_by_user_id: UUID | None
    changed_by_user_name: str | None
    changed_at: datetime
    changed_fields: list[str] = Field(validation_alias="changes")

    @field_validator("changed_fields", mode="before")
    @classmethod
    def read_changed_field_names(cls, changes: dict | None) -> list[str]:
        return list(changes or {})
