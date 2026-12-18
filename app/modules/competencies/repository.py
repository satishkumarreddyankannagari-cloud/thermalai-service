from app.common.utils import utc_now
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from app.common.file_constants import FileParentType, FilePurpose
from app.common.utils import generate_uuid
from app.modules.competencies.models import (
    ProfessionalProfileCertificate,
    UserProfessionalProfile,
    UserProfessionalProfileApplicationType,
)
from app.modules.configuration.models import DropdownOption
from app.modules.files.models import FileMaster


class CompetencyRepository:

    UPDATE_FIELDS = {
        "application_type_id",
        "certification_name",
        "certification_level",
        "issuing_organization",
        "certificate_number",
        "electrical_authorization",
        "training_details",
        "issue_date",
        "expiry_date",
        "certificate_file_id",
        "equipment_expertise",
        "years_of_experience",
        "previous_organization",
        "experience_description",
        "updated_at",
        "verification_status",
        "rejection_reason",
        "reviewed_by",
        "reviewed_at",
    }

    def __init__(self, db: Session):
        self.db = db

    def get_application_type(self, application_type_id: UUID):
        return (
            self.db.query(DropdownOption)
            .filter(
                DropdownOption.id == application_type_id,
                DropdownOption.dropdown_key == "application_type",
                DropdownOption.is_active.is_(True),
            )
            .first()
        )

    def create_profile(
        self,
        profile: UserProfessionalProfile,
    ):
        self.db.add(profile)
        self.db.flush()
        self.db.refresh(profile)
        return profile

    def get_profile(
        self,
        profile_id: UUID,
        user_id: UUID,
    ):
        return (
            self.db.query(UserProfessionalProfile)
            .filter(
                UserProfessionalProfile.id == profile_id,
                UserProfessionalProfile.user_id == user_id,
            )
            .first()
        )

    def get_profile_by_user(self, user_id: UUID):
        return (
            self.db.query(
                UserProfessionalProfile,
                DropdownOption.value.label("application_type_name"),
            )
            .outerjoin(
                DropdownOption,
                (
                    DropdownOption.id
                    == UserProfessionalProfile.application_type_id
                )
                & (
                    DropdownOption.dropdown_key
                    == "application_type"
                ),
            )
            .filter(
                UserProfessionalProfile.user_id == user_id,
            )
            .first()
        )

    def get_profiles(self, user_id: UUID):
        return (
            self.db.query(
                UserProfessionalProfile,
                DropdownOption.value.label("application_type_name"),
            )
            .outerjoin(
                DropdownOption,
                (
                    DropdownOption.id
                    == UserProfessionalProfile.application_type_id
                )
                & (
                    DropdownOption.dropdown_key
                    == "application_type"
                ),
            )
            .filter(
                UserProfessionalProfile.user_id == user_id,
            )
            .order_by(
                UserProfessionalProfile.created_at.desc()
            )
            .all()
        )

    def update_profile(
        self,
        profile: UserProfessionalProfile,
        data: dict,
    ):
        for field, value in data.items():
            if field not in self.UPDATE_FIELDS:
                raise ValueError(
                    f"Field '{field}' cannot be updated."
                )

            setattr(profile, field, value)

        self.db.flush()
        self.db.refresh(profile)
        return profile

    def delete_profile(self, profile: UserProfessionalProfile):
        self.delete_profile_application_types(profile.id)
        (
            self.db.query(ProfessionalProfileCertificate)
            .filter(ProfessionalProfileCertificate.profile_id == profile.id)
            .delete(synchronize_session=False)
        )
        self.db.delete(profile)
        self.db.flush()

    # -----------------------------------------------------
    # CERTIFICATES (one profile may hold several)
    # -----------------------------------------------------

    def get_certificates(
        self,
        profile_id: UUID,
    ) -> list[ProfessionalProfileCertificate]:
        return (
            self.db.query(ProfessionalProfileCertificate)
            .filter(ProfessionalProfileCertificate.profile_id == profile_id)
            .order_by(
                ProfessionalProfileCertificate.sort_order.asc(),
                ProfessionalProfileCertificate.created_at.asc(),
            )
            .all()
        )

    def lock_certificates(
        self,
        profile_id: UUID,
    ) -> list[ProfessionalProfileCertificate]:
        """
        Lock the profile row, then read its certificates. Both are locking
        reads, so the latest committed rows are seen even under MySQL's
        REPEATABLE READ snapshot.
        """
        (
            self.db.query(UserProfessionalProfile.id)
            .filter(UserProfessionalProfile.id == profile_id)
            .with_for_update()
            .first()
        )
        return (
            self.db.query(ProfessionalProfileCertificate)
            .filter(ProfessionalProfileCertificate.profile_id == profile_id)
            .order_by(ProfessionalProfileCertificate.sort_order.asc())
            .with_for_update()
            .all()
        )

    def get_certificate(
        self,
        certificate_id: UUID,
        profile_id: UUID,
    ) -> ProfessionalProfileCertificate | None:
        return (
            self.db.query(ProfessionalProfileCertificate)
            .filter(
                ProfessionalProfileCertificate.id == certificate_id,
                ProfessionalProfileCertificate.profile_id == profile_id,
            )
            .first()
        )

    def add_certificate(
        self,
        certificate: ProfessionalProfileCertificate,
    ) -> ProfessionalProfileCertificate:
        self.db.add(certificate)
        self.db.flush()
        return certificate

    def delete_certificate(
        self,
        certificate: ProfessionalProfileCertificate,
    ) -> None:
        self.db.delete(certificate)
        self.db.flush()

    # -----------------------------------------------------
    # PROFILE APPLICATION TYPES (multi-select skills)
    # -----------------------------------------------------

    def get_profile_application_types(
        self,
        profile: UserProfessionalProfile,
    ) -> list[tuple[UUID, str | None]]:
        """
        Return (id, name) for every application type on the profile, in
        selection order. Profiles saved before multi-select fall back to
        their single ``application_type_id`` column.
        """
        rows = (
            self.db.query(
                UserProfessionalProfileApplicationType.application_type_id,
                DropdownOption.value,
            )
            .outerjoin(
                DropdownOption,
                DropdownOption.id
                == UserProfessionalProfileApplicationType.application_type_id,
            )
            .filter(
                UserProfessionalProfileApplicationType.profile_id
                == profile.id,
            )
            .order_by(
                UserProfessionalProfileApplicationType.created_at.asc(),
                UserProfessionalProfileApplicationType.id.asc(),
            )
            .all()
        )

        if rows:
            return [(type_id, name) for type_id, name in rows]

        option = (
            self.db.query(DropdownOption)
            .filter(DropdownOption.id == profile.application_type_id)
            .first()
        )
        return [
            (
                profile.application_type_id,
                option.value if option else None,
            )
        ]

    def set_profile_application_types(
        self,
        profile_id: UUID,
        application_type_ids: list[UUID],
    ) -> None:
        """Replace the profile's application types with the given list."""
        self.delete_profile_application_types(profile_id)

        now = utc_now()
        for offset, application_type_id in enumerate(application_type_ids):
            self.db.add(
                UserProfessionalProfileApplicationType(
                    id=generate_uuid(),
                    profile_id=profile_id,
                    application_type_id=application_type_id,
                    # Distinct timestamps keep the selection order stable.
                    created_at=now + timedelta(microseconds=offset),
                )
            )
        self.db.flush()

    def delete_profile_application_types(self, profile_id: UUID) -> None:
        (
            self.db.query(UserProfessionalProfileApplicationType)
            .filter(
                UserProfessionalProfileApplicationType.profile_id
                == profile_id,
            )
            .delete(synchronize_session=False)
        )
        self.db.flush()

    def get_file(
        self,
        file_id: UUID,
        user_id: UUID,
        profile_id: UUID,
    ):
        return (
            self.db.query(FileMaster)
            .filter(
                FileMaster.id == file_id,
                FileMaster.uploaded_by == user_id,
                FileMaster.parent_type
                == FileParentType.USER_COMPETENCIES.value,
                FileMaster.parent_id == profile_id,
                FileMaster.purpose
                == FilePurpose.COMPETENCY_CERTIFICATE.value,
                FileMaster.scan_status == "CLEAN",
                FileMaster.is_deleted.is_(False),
            )
            .first()
        )