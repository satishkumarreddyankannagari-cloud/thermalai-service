from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ReportTemplateBase(BaseModel):
    customer_id: UUID | None = None
    name: str = Field(..., min_length=1, max_length=150)
    logo_url: str | None = Field(default=None, max_length=500)
    primary_color: str | None = Field(default=None, max_length=20)
    secondary_color: str | None = Field(default=None, max_length=20)
    header_text: str | None = None
    footer_text: str | None = None
    # List of standard clause strings
    standard_clauses: list[str] | None = None
    # List of recommendation strings (recommendation library)
    recommendation_library: list[str] | None = None
    disclaimer: str | None = None
    is_active: bool = True

    # ── Size controls ──────────────────────────────────────────────────────────
    logo_width: int | None = Field(default=None, ge=10, le=400)
    logo_height: int | None = Field(default=None, ge=10, le=200)
    header_font_size: float | None = Field(default=None, ge=6, le=36)
    footer_font_size: float | None = Field(default=None, ge=6, le=24)
    title_font_size: float | None = Field(default=None, ge=8, le=48)
    body_font_size: float | None = Field(default=None, ge=6, le=18)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Template name cannot be empty")
        return value


class ReportTemplateCreate(ReportTemplateBase):
    disclaimer: str = Field(..., min_length=1)

    @field_validator("disclaimer")
    @classmethod
    def require_disclaimer(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Disclaimer is required")
        return value


class ReportTemplateUpdate(BaseModel):
    customer_id: UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=150)
    logo_url: str | None = Field(default=None, max_length=500)
    primary_color: str | None = Field(default=None, max_length=20)
    secondary_color: str | None = Field(default=None, max_length=20)
    header_text: str | None = None
    footer_text: str | None = None
    standard_clauses: list[str] | None = None
    recommendation_library: list[str] | None = None
    disclaimer: str | None = None
    is_active: bool | None = None

    # ── Size controls ──────────────────────────────────────────────────────────
    logo_width: int | None = Field(default=None, ge=10, le=400)
    logo_height: int | None = Field(default=None, ge=10, le=200)
    header_font_size: float | None = Field(default=None, ge=6, le=36)
    footer_font_size: float | None = Field(default=None, ge=6, le=24)
    title_font_size: float | None = Field(default=None, ge=8, le=48)
    body_font_size: float | None = Field(default=None, ge=6, le=18)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Template name cannot be empty")
        return value

    @field_validator("disclaimer")
    @classmethod
    def require_disclaimer(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Disclaimer is required")
        return value


class ReportTemplateResponse(ReportTemplateBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    # client_name is computed at read time from the clients table — never stored
    client_name: str | None = None
    created_at: datetime
    updated_at: datetime
    created_by: UUID | None
    updated_by: UUID | None
