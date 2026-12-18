from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.common.utils import to_timezone


ReplacementCameraRequestType = Literal["EXISTING_PROFILE", "NEW_PROFILE"]
ReplacementCameraRequestStatus = Literal[
    "PENDING_APPROVAL", "APPROVED", "REJECTED"
]


class ReplacementCameraSpecifications(BaseModel):
    manufacturer: str = Field(..., min_length=1, max_length=150)
    model: str = Field(..., min_length=1, max_length=150)
    resolution_width: int = Field(..., gt=0, le=100000)
    resolution_height: int = Field(..., gt=0, le=100000)
    default_emissivity: float = Field(..., gt=0, le=1)
    accuracy: str | None = Field(default=None, max_length=100)
    supported_formats: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("manufacturer", "model")
    @classmethod
    def trim_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field cannot be blank")
        return value

    @field_validator("accuracy")
    @classmethod
    def trim_accuracy(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    @field_validator("supported_formats")
    @classmethod
    def validate_supported_formats(cls, values: list[str]) -> list[str]:
        cleaned = []
        for value in values:
            item = value.strip().lower().lstrip(".")
            if not item:
                continue
            if len(item) > 20 or any(char in item for char in ",/;\\"):
                raise ValueError("Each supported format must be a short extension")
            if item in {
                "exe", "bat", "cmd", "sh", "bin", "msi", "dll", "so",
                "dylib", "elf", "com", "scr", "vbs", "ps1", "app",
                "jar", "war", "py", "js", "html", "htm", "php", "pdf",
                "mp4", "avi", "mov", "mkv", "zip", "tar", "gz", "7z", "rar",
            }:
                raise ValueError(f"Unsupported camera format: {item}")
            if item not in cleaned:
                cleaned.append(item)
        combined = ", ".join(cleaned)
        if len(combined) > 150:
            raise ValueError("Combined supported formats must be 150 characters or fewer")
        return cleaned


class CreateReplacementCameraRequest(BaseModel):
    request_type: ReplacementCameraRequestType
    replacement_profile_id: UUID | None = None
    replacement_camera: ReplacementCameraSpecifications | None = None
    replacement_reason: str = Field(..., min_length=1, max_length=2000)

    @field_validator("replacement_reason")
    @classmethod
    def trim_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Please provide a reason for replacement")
        return value

    @model_validator(mode="after")
    def validate_request_option(self) -> "CreateReplacementCameraRequest":
        if self.request_type == "EXISTING_PROFILE":
            if self.replacement_profile_id is None:
                raise ValueError("Select an approved replacement camera profile")
            if self.replacement_camera is not None:
                raise ValueError("Do not send new camera specifications for an existing profile")
        else:
            if self.replacement_camera is None:
                raise ValueError("Enter the new replacement camera specifications")
            if self.replacement_profile_id is not None:
                raise ValueError("Do not send a profile ID when submitting new specifications")
        return self


class RejectReplacementCameraRequest(BaseModel):
    rejection_reason: str = Field(..., min_length=1, max_length=2000)

    @field_validator("rejection_reason")
    @classmethod
    def trim_rejection_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Please provide a rejection reason")
        return value


class ReplacementCameraRequestResponse(BaseModel):
    id: UUID
    ticket_id: UUID
    existing_camera_profile_id: UUID
    replacement_profile_id: UUID | None = None
    created_profile_id: UUID | None = None
    request_type: ReplacementCameraRequestType
    manufacturer: str
    model: str
    resolution_width: int
    resolution_height: int
    default_emissivity: float
    accuracy: str | None = None
    supported_format: str | None = None
    replacement_reason: str
    status: ReplacementCameraRequestStatus
    submitted_by: UUID
    submitted_at: datetime
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    rejection_reason: str | None = None
    updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)

    @field_validator("submitted_at", "reviewed_at", "updated_at")
    @classmethod
    def normalize_timestamps_to_utc(cls, value: datetime | None) -> datetime | None:
        return to_timezone(value, "UTC")
