from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


CompetencyStatus = Literal[
    "DRAFT",
    "PENDING",
    "VERIFIED",
    "REJECTED",
]


def _merge_application_type_ids(
    application_type_ids: list[UUID] | None,
    application_type_id: UUID | None,
) -> list[UUID] | None:
    """
    Combine the multi-select list with the legacy single field, keeping
    the selection order and dropping duplicates.
    """
    if application_type_ids is None and application_type_id is None:
        return None

    merged: list[UUID] = []
    for value in [*(application_type_ids or []), application_type_id]:
        if value is not None and value not in merged:
            merged.append(value)
    return merged


class ProfessionalCertificateInput(BaseModel):
    """One certificate on the professional profile form."""

    # Existing certificate to update; omitted for a newly added one.
    id: UUID | None = None

    certification_name: str = Field(
        ...,
        min_length=1,
        max_length=200,
    )
    certification_level: str | None = Field(
        default=None,
        max_length=100,
    )
    issuing_organization: str | None = Field(
        default=None,
        max_length=200,
    )
    certificate_number: str | None = Field(
        default=None,
        max_length=100,
    )
    electrical_authorization: str | None = Field(
        default=None,
        max_length=200,
    )
    issue_date: date | None = None
    expiry_date: date | None = None

    @model_validator(mode="after")
    def validate_certificate(self):
        self.certification_name = self.certification_name.strip()
        if not self.certification_name:
            raise ValueError("Certification name is required.")
        if (
            self.issue_date is not None
            and self.expiry_date is not None
            and self.expiry_date < self.issue_date
        ):
            raise ValueError(
                "Expiry date cannot be earlier than issue date."
            )
        return self


def _normalize_certificates(model) -> None:
    """
    Resolve the "Do you have a certificate?" answer and the certificate list.

    * has_certificate = True  -> at least one certificate is required
    * has_certificate = False -> the certificate list is cleared
    * neither sent, but the legacy single certification_name is -> treated
      as one certificate (older clients)
    """
    if model.has_certificate is None and model.certificates is not None:
        model.has_certificate = bool(model.certificates)

    if model.has_certificate is None and model.certification_name:
        model.has_certificate = True
        model.certificates = [
            ProfessionalCertificateInput(
                certification_name=model.certification_name,
                certification_level=model.certification_level,
                issuing_organization=model.issuing_organization,
                certificate_number=model.certificate_number,
                electrical_authorization=model.electrical_authorization,
                issue_date=model.issue_date,
                expiry_date=model.expiry_date,
            )
        ]

    if model.has_certificate is True and not model.certificates:
        raise ValueError("Add at least one certificate.")

    if model.has_certificate is False:
        model.certificates = []


class ProfessionalProfileCreate(BaseModel):
    # Multi-select: a site engineer may hold several skills.
    application_type_ids: list[UUID] | None = None
    # Legacy single value; still accepted and merged into the list.
    application_type_id: UUID | None = None

    # "Do you have a certificate?" (Yes / No) and the certificates.
    has_certificate: bool | None = None
    certificates: list[ProfessionalCertificateInput] | None = None

    # Legacy single-certificate fields (older clients). Converted into
    # one entry of `certificates` when `certificates` is not sent.
    certification_name: str | None = Field(
        default=None,
        max_length=200,
    )
    certification_level: str | None = Field(
        default=None,
        max_length=100,
    )
    issuing_organization: str | None = Field(
        default=None,
        max_length=200,
    )
    certificate_number: str | None = Field(
        default=None,
        max_length=100,
    )
    electrical_authorization: str | None = Field(
        default=None,
        max_length=200,
    )
    training_details: str | None = None
    issue_date: date | None = None
    expiry_date: date | None = None

    # Experience details
    equipment_expertise: str | None = Field(
        default=None,
        max_length=500,
    )
    years_of_experience: Decimal | None = Field(
        default=None,
        ge=0,
        le=99.9,
        decimal_places=1,
    )
    previous_organization: str | None = Field(
        default=None,
        max_length=200,
    )
    experience_description: str | None = None

    @model_validator(mode="after")
    def validate_application_types(self):
        merged = _merge_application_type_ids(
            self.application_type_ids,
            self.application_type_id,
        )
        if not merged:
            raise ValueError(
                "Select at least one application type."
            )
        self.application_type_ids = merged
        self.application_type_id = merged[0]
        return self

    @model_validator(mode="after")
    def validate_dates(self):
        if (
            self.issue_date is not None
            and self.expiry_date is not None
            and self.expiry_date < self.issue_date
        ):
            raise ValueError(
                "Expiry date cannot be earlier than issue date."
            )
        return self

    @model_validator(mode="after")
    def validate_certificates(self):
        if self.certification_name is not None:
            self.certification_name = self.certification_name.strip() or None
        _normalize_certificates(self)
        if self.has_certificate is None:
            self.has_certificate = False
            self.certificates = []
        return self


class ProfessionalProfileUpdate(BaseModel):
    # Multi-select: when sent, replaces the profile's application types.
    application_type_ids: list[UUID] | None = None
    # Legacy single value; still accepted and merged into the list.
    application_type_id: UUID | None = None

    # When sent, replaces the profile's certificates (ids keep existing ones).
    has_certificate: bool | None = None
    certificates: list[ProfessionalCertificateInput] | None = None

    # Legacy single-certificate fields (older clients).
    certification_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
    )
    certification_level: str | None = Field(
        default=None,
        max_length=100,
    )
    issuing_organization: str | None = Field(
        default=None,
        max_length=200,
    )
    certificate_number: str | None = Field(
        default=None,
        max_length=100,
    )
    electrical_authorization: str | None = Field(
        default=None,
        max_length=200,
    )
    training_details: str | None = None
    issue_date: date | None = None
    expiry_date: date | None = None

    equipment_expertise: str | None = Field(
        default=None,
        max_length=500,
    )
    years_of_experience: Decimal | None = Field(
        default=None,
        ge=0,
        le=99.9,
        decimal_places=1,
    )
    previous_organization: str | None = Field(
        default=None,
        max_length=200,
    )
    experience_description: str | None = None

    @model_validator(mode="after")
    def validate_application_types(self):
        sent = (
            "application_type_ids" in self.model_fields_set
            or "application_type_id" in self.model_fields_set
        )
        if not sent:
            return self

        merged = _merge_application_type_ids(
            self.application_type_ids,
            self.application_type_id,
        )
        if not merged:
            raise ValueError(
                "Select at least one application type."
            )
        self.application_type_ids = merged
        self.application_type_id = merged[0]
        return self

    @model_validator(mode="after")
    def validate_dates(self):
        if (
            self.issue_date is not None
            and self.expiry_date is not None
            and self.expiry_date < self.issue_date
        ):
            raise ValueError(
                "Expiry date cannot be earlier than issue date."
            )
        return self

    @model_validator(mode="after")
    def validate_certificates(self):
        # Certificates change only when the client sends them. Legacy
        # single-certificate fields are NOT converted here: the service
        # applies them to the first certificate so its file is kept.
        if self.has_certificate is True and not self.certificates:
            raise ValueError("Add at least one certificate.")
        if self.has_certificate is False:
            self.certificates = []
        return self


class ProfessionalCertificateResponse(BaseModel):
    id: UUID
    sort_order: int
    certification_name: str
    certification_level: str | None
    issuing_organization: str | None
    certificate_number: str | None
    electrical_authorization: str | None
    issue_date: date | None
    expiry_date: date | None
    certificate_file_id: UUID | None
    certificate_file_name: str | None = None


class ProfessionalProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    # First selected application type (kept for backward compatibility).
    application_type_id: UUID
    application_type_name: str | None = None
    # All selected application types (skills).
    application_type_ids: list[UUID] = Field(default_factory=list)
    application_type_names: list[str] = Field(default_factory=list)

    # "Do you have a certificate?" and every certificate with its file.
    has_certificate: bool = False
    certificates: list[ProfessionalCertificateResponse] = Field(
        default_factory=list
    )

    # Legacy fields: mirror the first certificate (empty when none).
    certification_name: str | None
    certification_level: str | None
    issuing_organization: str | None
    certificate_number: str | None
    electrical_authorization: str | None
    training_details: str | None
    issue_date: date | None
    expiry_date: date | None
    certificate_file_id: UUID | None

    equipment_expertise: str | None
    years_of_experience: Decimal | None
    previous_organization: str | None
    experience_description: str | None

    verification_status: CompetencyStatus
    rejection_reason: str | None
    reviewed_by: UUID | None
    reviewed_at: datetime | None

    created_at: datetime
    updated_at: datetime | None


class ProfessionalProfileSubmitResponse(BaseModel):
    id: UUID
    verification_status: CompetencyStatus
    message: str


class ProfessionalProfileDeleteResponse(BaseModel):
    message: str


class CertificateUploadResponse(BaseModel):
    profile_id: UUID
    # The certificate the file belongs to (None for the legacy endpoint
    # on a profile that has no certificate rows).
    certificate_id: UUID | None = None
    certificate_file_id: UUID
    file_name: str
    verification_status: CompetencyStatus
    message: str


# =========================================================
# ST-056 - ADMIN REVIEW OF SITE ENGINEER PROFESSIONAL PROFILE
# =========================================================

class AdminProfessionalProfileResponse(ProfessionalProfileResponse):
    """Professional profile as seen by the reviewing Admin."""

    engineer_name: str
    engineer_email: str
    certificate_file_name: str | None = None
    reviewed_by_name: str | None = None
    # ELIGIBLE / EXPIRING_SOON / EXPIRED / PENDING / NOT_VERIFIED
    competency_status: str
    competency_label: str


class ProfessionalProfileReviewRequest(BaseModel):
    decision: Literal["VERIFY", "REJECT"]
    reason: str | None = Field(
        default=None,
        max_length=1000,
    )

    @model_validator(mode="after")
    def validate_reason(self):
        if self.reason is not None:
            self.reason = self.reason.strip() or None

        if self.decision == "REJECT" and not self.reason:
            raise ValueError(
                "A rejection reason is required when rejecting professional details."
            )
        return self


class ProfessionalProfileReviewResponse(BaseModel):
    id: UUID
    user_id: UUID
    verification_status: CompetencyStatus
    rejection_reason: str | None
    reviewed_by: UUID | None
    reviewed_at: datetime | None
    message: str