from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class UploadPolicyUpdate(BaseModel):
    max_size_mb: int = Field(ge=1, le=50)
    allowed_extensions: list[str] = Field(min_length=1, max_length=20)

    @field_validator("allowed_extensions")
    @classmethod
    def normalize_extensions(cls, extensions: list[str]) -> list[str]:
        normalized = [value.strip().lower() for value in extensions]
        if any(not value.startswith(".") for value in normalized):
            raise ValueError("File extensions must start with a dot.")
        if len(set(normalized)) != len(normalized):
            raise ValueError("File extensions must not contain duplicates.")
        return normalized


class UploadPolicyResponse(BaseModel):
    id: str
    category_key: str
    label: str
    max_size_mb: int
    allowed_extensions: list[str]
    allowed_mime_types: list[str]
    # Every extension an Admin may enable for this category (the allowlist ceiling).
    supported_extensions: list[str]
    # Highest max_size_mb an Admin may set (settings.UPLOAD_MAX_ALLOWED_MB).
    max_allowed_size_mb: int
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
