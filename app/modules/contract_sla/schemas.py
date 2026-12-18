from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class ContractCreate(BaseModel):
    contract_number: str = Field(
        ...,
        min_length=1,
        max_length=100,
    )

    status: str = Field(
        ...,
        min_length=1,
        max_length=50,
    )

    start_date: date
    end_date: date

    annual_value: Decimal = Field(
        ...,
        ge=0,
        max_digits=15,
        decimal_places=2,
    )

    currency: str = Field(
        ...,
        min_length=3,
        max_length=3,
    )

    inspection_frequency: str = Field(
        ...,
        min_length=1,
        max_length=100,
    )

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()


class ContractUpdate(BaseModel):
    contract_number: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )

    status: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
    )

    start_date: date | None = None
    end_date: date | None = None

    annual_value: Decimal | None = Field(
        default=None,
        ge=0,
        max_digits=15,
        decimal_places=2,
    )

    currency: str | None = Field(
        default=None,
        min_length=3,
        max_length=3,
    )

    inspection_frequency: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )

    @field_validator("currency")
    @classmethod
    def normalize_currency(
        cls,
        value: str | None,
    ) -> str | None:
        return value.upper() if value else value


class ContractResponse(BaseModel):
    id: UUID
    client_id: UUID
    contract_number: str
    status: str
    start_date: date
    end_date: date
    annual_value: Decimal
    currency: str
    inspection_frequency: str
    is_deleted: bool
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True,
    }

class ContractOptionResponse(BaseModel):
    id: UUID
    contract_number: str

    model_config = {
        "from_attributes": True,
    }


class SLACreate(BaseModel):
    time_to_accept: int = Field(
        ...,
        ge=0,
    )

    time_to_visit: int = Field(
        ...,
        ge=0,
    )

    time_to_report: int = Field(
        ...,
        ge=0,
    )


class SLAUpdate(BaseModel):
    time_to_accept: int | None = Field(
        default=None,
        ge=0,
    )

    time_to_visit: int | None = Field(
        default=None,
        ge=0,
    )

    time_to_report: int | None = Field(
        default=None,
        ge=0,
    )


class SLAResponse(BaseModel):
    id: UUID
    contract_id: UUID
    time_to_accept: int
    time_to_visit: int
    time_to_report: int
    is_deleted: bool
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True,
    }


class DeleteContractResponse(BaseModel):
    message: str


class DeleteSLAResponse(BaseModel):
    message: str


class ContractDocumentResponse(BaseModel):
    id: UUID
    contract_id: UUID
    document_name: str
    document_url: str
    is_deleted: bool
    deleted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True,
    }


class DeleteContractDocumentResponse(BaseModel):
    message: str