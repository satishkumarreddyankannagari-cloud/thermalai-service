from app.common.utils import utc_now
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class UserProfessionalProfile(Base):
    __tablename__ = "user_professional_profiles"

    __table_args__ = (
        Index(
            "ix_user_professional_profiles_user_application",
            "user_id",
            "application_type_id",
        ),
        Index(
            "ix_user_professional_profiles_verification_status",
            "verification_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    certificates: Mapped[list["ProfessionalProfileCertificate"]] = relationship(
        viewonly=True
    )

    user_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )

    application_type_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("common_config_options.id"),
        nullable=False,
        index=True,
    )

    # Certification details. Since multiple certificates are supported these
    # columns mirror the FIRST certificate (see ProfessionalProfileCertificate)
    # for backward compatibility. The name is NOT NULL, so it is "" when the
    # engineer has no certificate.
    certification_name: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
    )
    certification_level: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    issuing_organization: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )
    certificate_number: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    electrical_authorization: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )
    training_details: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    issue_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )
    expiry_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )
    certificate_file_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("file_master.id"),
        nullable=True,
    )

    # Experience details
    equipment_expertise: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )
    years_of_experience: Mapped[Decimal | None] = mapped_column(
        Numeric(4, 1),
        nullable=True,
    )
    previous_organization: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )
    experience_description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # Approval details
    verification_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="DRAFT",
    )
    rejection_reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    reviewed_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
        onupdate=utc_now,
    )


class UserProfessionalProfileApplicationType(Base):
    """
    All application types (skills) selected on a professional profile.

    A site engineer may hold several skills (e.g. Solar + Motor). The
    profile's own ``application_type_id`` column keeps the first selected
    type for backward compatibility; profiles created before this table
    existed have no rows here and fall back to that column.
    """

    __tablename__ = "user_professional_profile_application_types"

    __table_args__ = (
        UniqueConstraint(
            "profile_id",
            "application_type_id",
            name="uq_professional_profile_application_type",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    profile_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("user_professional_profiles.id"),
        nullable=False,
        index=True,
    )

    application_type_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("common_config_options.id"),
        nullable=False,
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )


class ProfessionalProfileCertificate(Base):
    """
    One certificate of a Site Engineer's professional profile.

    A profile may hold several certificates (the engineer clicks "+" to add
    another). Each certificate has its own uploaded file. Profiles saved
    before this table existed keep their single certificate on the profile
    row and are copied here as "Certificate 1" when first read.
    """

    __tablename__ = "professional_profile_certificates"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    profile_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("user_professional_profiles.id"),
        nullable=False,
        index=True,
    )

    # Display / save order of the certificates on the profile.
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    certification_name: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
    )
    certification_level: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    issuing_organization: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )
    certificate_number: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    electrical_authorization: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )
    issue_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )
    expiry_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
    )

    # Required before the profile can be submitted (checked in the service);
    # empty until the file is uploaded after saving the details.
    certificate_file_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("file_master.id"),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
        onupdate=utc_now,
    )
