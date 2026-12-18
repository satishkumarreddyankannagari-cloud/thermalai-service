from datetime import date, datetime
from uuid import UUID
from decimal import Decimal
import re

import phonenumbers
from pydantic import BaseModel, Field, field_validator, model_validator

from app.common.utils import validate_timezone,normalize_status,normalize_pan,normalize_gstin


class ClientCreate(BaseModel):
    client_code: str = Field(..., min_length=1, max_length=50)

    name: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Client / company name",
    )

    industry: str = Field(..., min_length=1, max_length=150)
    status: str = "Active"

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, value):
        return normalize_status(value)

    service_model: str = Field(..., min_length=1, max_length=100)

    email: str = Field(..., max_length=255)

    country_code: str = Field(
        ...,
        max_length=10,
        pattern=r"^\+\d{1,4}$",
    )

    phone: str = Field(
        ...,
        min_length=10,
        max_length=10,
        pattern=r"^\d{10}$",
    )

    company_registered_address: str = Field(
        ...,
        min_length=1,
    )

    city: str = Field(..., max_length=100)

    state: str | None = Field(default=None, max_length=100)

    country: str = Field(..., max_length=100)
    gstin: str | None = None
    @field_validator("gstin", mode="before")
    @classmethod
    def validate_gstin(cls, value):
        return normalize_gstin(value)
    pan: str | None = None
    @field_validator("pan", mode="before")
    @classmethod
    def validate_pan(cls, value):
        return normalize_pan(value)
    pin_zip_code: str | None = Field(
        default=None,
        max_length=20,
    )

    timezone: str = Field(..., max_length=100)

    @field_validator("timezone")
    @classmethod
    def validate_client_timezone(cls, value: str) -> str:
        return validate_timezone(value)

class ClientUpdate(BaseModel):

    client_code: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
    )

    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
    )

    industry: str | None = Field(
        default=None,
        min_length=1,
        max_length=150,
    )
    status: str | None = None

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, value):
        return normalize_status(value)

    service_model: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
    )

    email: str | None = Field(
        default=None,
        max_length=255,
    )

    country_code: str | None = Field(
        default=None,
        max_length=10,
        pattern=r"^\+\d{1,4}$",
    )

    phone: str | None = Field(
        default=None,
        min_length=10,
        max_length=10,
        pattern=r"^\d{10}$",
    )

    company_registered_address: str | None = Field(
        default=None,
        min_length=1,
    )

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
    gstin: str | None = None
    pan: str | None = None

    pin_zip_code: str | None = Field(
        default=None,
        max_length=20,
    )

    timezone: str | None = Field(
        default=None,
        max_length=100,
    )

    @field_validator("timezone")
    @classmethod
    def validate_client_timezone(
        cls,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None

        return validate_timezone(value)


class ClientResponse(BaseModel):

    id: UUID

    client_code: str
    name: str
    industry: str
    status: str
    service_model: str
    health: int

    email: str | None = None
    phone: str | None = None
    country_code: str | None = None
    company_registered_address: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None
    gstin: str | None = None
    pan: str | None = None
    pin_zip_code: str | None = None
    timezone: str

    is_deleted: bool
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

class ClientListResponse(BaseModel):
    id: UUID
    client_code: str
    name: str
    industry: str
    status: str
    service_model: str
    site_count: int
    asset_count: int
    contract_number: str | None = None
    annual_value: Decimal | None = None
    currency: str | None = None
    contract_status: str | None = None
    inspection_frequency: str | None = None
    health: int

    model_config = {
        "from_attributes": True,
    }

class ClientOptionResponse(BaseModel):
    id: UUID
    name: str

class DashboardSummaryResponse(BaseModel):
    total_clients: int
    total_sites: int
    total_assets: int
    active_contracts: int

class ClientDetailSiteResponse(BaseModel):
    id: UUID
    name: str
    code: str
    city: str | None = None
    state: str | None = None
    country: str | None = None
    asset_count: int

    model_config = {
        "from_attributes": True,
    }


class ClientDetailSLAResponse(BaseModel):
    id: UUID
    time_to_accept: int
    time_to_visit: int
    time_to_report: int

    model_config = {
        "from_attributes": True,
    }


class ClientDetailContractResponse(BaseModel):
    id: UUID
    contract_number: str
    status: str
    start_date: date
    end_date: date
    annual_value: Decimal
    currency: str
    inspection_frequency: str
    slas: list[ClientDetailSLAResponse]

    model_config = {
        "from_attributes": True,
    }


class ClientDetailResponse(BaseModel):
    id: UUID
    client_code: str
    name: str
    industry: str
    status: str
    service_model: str
    health: int

    email: str | None = None
    phone: str | None = None
    country_code: str | None = None
    company_registered_address: str | None = None
    city: str | None = None
    state: str | None = None
    country: str | None = None
    gstin: str | None = None
    pan: str | None = None
    pin_zip_code: str | None = None
    timezone: str
    site_count: int
    asset_count: int

    sites: list[ClientDetailSiteResponse]
    contracts: list[ClientDetailContractResponse]

    is_deleted: bool
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True,
    }

class DeleteClientResponse(BaseModel):
    message: str


# Contact phone validation rules:
# - New requests may send a separate country calling code (for example +91)
#   and a national phone number (for example 9876543210).
# - The phonenumbers package validates the combined number according to the
#   selected country's numbering plan, so national number lengths can vary.
# - Older requests that omit country_code retain the previous 10-15 digit
#   phone format for backward compatibility.
_COUNTRY_CALLING_CODE_PATTERN = re.compile(r"^\+[1-9]\d{0,2}$")
_LEGACY_CONTACT_PHONE_PATTERN = re.compile(r"^\+?[0-9]{10,15}$")
_LOCAL_CONTACT_PHONE_PATTERN = re.compile(r"^[0-9\s().-]{1,30}$")


def _normalize_contact_phone(
    phone: str | None,
    country_code: str | None,
) -> str | None:
    if phone is None:
        return None

    raw_phone = phone.strip()
    if not raw_phone:
        return None

    normalized_country_code = (
        country_code.strip() if country_code is not None else None
    )

    # Legacy API clients may continue sending the complete phone number in
    # one field. Keep the old format valid when no separate country code is sent.
    if not normalized_country_code:
        if not _LEGACY_CONTACT_PHONE_PATTERN.fullmatch(raw_phone):
            raise ValueError(
                "Enter a valid phone number. Without a separate country code, "
                "use 10-15 digits and an optional leading '+'."
            )
        return raw_phone

    if not _COUNTRY_CALLING_CODE_PATTERN.fullmatch(normalized_country_code):
        raise ValueError(
            "Country calling code must be in international format, such as +91."
        )

    calling_code = int(normalized_country_code[1:])
    regions = phonenumbers.COUNTRY_CODE_TO_REGION_CODE.get(calling_code)
    if not regions:
        raise ValueError("The selected country calling code is not supported.")

    # Be tolerant of a legacy full international number when the caller has
    # also supplied the same separate calling code; store only the national part.
    if raw_phone.startswith("+"):
        if raw_phone.startswith(normalized_country_code):
            raw_phone = raw_phone[len(normalized_country_code):]
        else:
            raise ValueError(
                "Enter the national phone number without a country calling code."
            )

    if not _LOCAL_CONTACT_PHONE_PATTERN.fullmatch(raw_phone):
        raise ValueError(
            "Enter the national phone number using digits only (spaces, '+', "
            "hyphens and parentheses are not required)."
        )

    national_digits = re.sub(r"\D", "", raw_phone)
    if not national_digits:
        raise ValueError("Phone number must contain digits.")

    # Parse against every region that shares this calling code. This handles
    # shared plans such as +1 and also lets the library remove national trunk
    # prefixes where applicable. Non-geographical calling codes use E.164 parsing.
    for region in regions:
        if region == "001":
            continue
        try:
            parsed = phonenumbers.parse(raw_phone, region)
        except phonenumbers.NumberParseException:
            continue

        if (
            parsed.country_code == calling_code
            and phonenumbers.is_valid_number(parsed)
        ):
            return national_digits

    # Fallback for non-geographical calling codes and numbers already entered
    # in national-significant-number form.
    try:
        parsed = phonenumbers.parse(
            f"{normalized_country_code}{national_digits}",
            None,
        )
    except phonenumbers.NumberParseException:
        parsed = None

    if (
        parsed is not None
        and parsed.country_code == calling_code
        and phonenumbers.is_valid_number(parsed)
    ):
        return national_digits

    raise ValueError(
        "The phone number is not valid for the selected country calling code. "
        "Check the number of digits and try again."
    )


class ContactCreate(BaseModel):
    name: str = Field(
        ...,
        min_length=1,
        max_length=200,
    )

    designation: str | None = Field(
        default=None,
        max_length=150,
    )

    email: str | None = Field(
        default=None,
        max_length=255,
    )

    country_code: str | None = Field(
        default=None,
        max_length=4,
        description="International telephone calling code, for example +91.",
    )

    phone: str | None = Field(
        default=None,
        max_length=30,
        description=(
            "National phone number without the calling code when country_code "
            "is supplied. Number length is validated for that country's plan."
        ),
    )

    is_primary: bool = False

    @field_validator("country_code")
    @classmethod
    def validate_contact_country_code(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = value.strip()
        if not _COUNTRY_CALLING_CODE_PATTERN.fullmatch(normalized):
            raise ValueError(
                "Country calling code must be in international format, such as +91."
            )
        if int(normalized[1:]) not in phonenumbers.COUNTRY_CODE_TO_REGION_CODE:
            raise ValueError("The selected country calling code is not supported.")
        return normalized

    @model_validator(mode="after")
    def validate_contact_phone(self):
        self.phone = _normalize_contact_phone(self.phone, self.country_code)
        return self


class ContactUpdate(BaseModel):
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
    )

    designation: str | None = Field(
        default=None,
        max_length=150,
    )

    email: str | None = Field(
        default=None,
        max_length=255,
    )

    country_code: str | None = Field(
        default=None,
        max_length=4,
        description="International telephone calling code, for example +91.",
    )

    phone: str | None = Field(
        default=None,
        max_length=30,
        description=(
            "National phone number without the calling code when country_code "
            "is supplied. Number length is validated for that country's plan."
        ),
    )

    is_primary: bool | None = None

    @field_validator("country_code")
    @classmethod
    def validate_contact_country_code(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return value
        normalized = value.strip()
        if not _COUNTRY_CALLING_CODE_PATTERN.fullmatch(normalized):
            raise ValueError(
                "Country calling code must be in international format, such as +91."
            )
        if int(normalized[1:]) not in phonenumbers.COUNTRY_CODE_TO_REGION_CODE:
            raise ValueError("The selected country calling code is not supported.")
        return normalized


class ContactResponse(BaseModel):
    id: UUID
    client_id: UUID
    name: str
    designation: str | None = None
    email: str | None = None
    country_code: str | None = None
    phone: str | None = None
    is_primary: bool
    is_deleted: bool
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime