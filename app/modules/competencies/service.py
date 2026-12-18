import hashlib
import json
import logging

from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.common.file_constants import (
    FileParentType,
    FilePurpose,
)
from app.common.minio_service import MinIOService
from app.common.utils import (
    generate_uuid,
    normalize_name,
    utc_now,
)
from app.core.exceptions import AppException
from app.modules.competencies.models import (
    ProfessionalProfileCertificate,
    UserProfessionalProfile,
)
from app.modules.competencies.repository import CompetencyRepository
from app.modules.configuration.models import DropdownOption
from app.modules.files.file_metadata_service import FileMetadataService
from app.modules.upload_policies.service import (
    EXTENSION_MIME_TYPES,
    validate_upload_bytes,
)
from app.modules.roles.models import Role
from app.modules.users.models import User
from app.modules.notifications.service import NotificationService
from app.modules.audit_logs.utils import calculate_changes

logger = logging.getLogger(__name__)


class CompetencyService:

    def __init__(self, db: Session):
        self.db = db
        self.repository = CompetencyRepository(db)
        self.minio = MinIOService()

    # -----------------------------------------------------
    # AUTHORIZATION
    # -----------------------------------------------------

    def _validate_site_engineer(self, current_user: User):
        role = (
            self.db.query(Role)
            .filter(
                Role.id == current_user.role_id,
                Role.is_deleted.is_(False),
            )
            .first()
        )

        if (
            role is None
            or normalize_name(role.name) != "SITE_ENGINEER"
        ):
            raise AppException(
                "Only Site Engineers can manage their professional profile.",
                status_code=403,
            )

    # -----------------------------------------------------
    # APPLICATION TYPE
    # -----------------------------------------------------

    def _validate_application_type(
        self,
        application_type_id: UUID,
    ) -> DropdownOption:
        option = self.repository.get_application_type(
            application_type_id
        )

        if option is None:
            raise AppException(
                "Invalid or inactive Application Type.",
                status_code=422,
            )

        return option

    def _validate_application_types(
        self,
        application_type_ids: list[UUID] | None,
    ) -> list[UUID]:
        """Validate every selected application type (multi-select)."""
        if not application_type_ids:
            raise AppException(
                "Select at least one application type.",
                status_code=422,
            )

        for application_type_id in application_type_ids:
            self._validate_application_type(application_type_id)

        return application_type_ids

    # -----------------------------------------------------
    # CERTIFICATES (several per profile, each with its own file)
    # -----------------------------------------------------

    CERTIFICATE_FIELDS = (
        "certification_name",
        "certification_level",
        "issuing_organization",
        "certificate_number",
        "electrical_authorization",
        "issue_date",
        "expiry_date",
    )

    @staticmethod
    def _require_different_numbers(certificates: list) -> None:
        """
        Certificates of one profile must have different numbers (ignoring
        case and outer spaces). The number is optional: empty ones are fine.
        """
        seen: dict[str, int] = {}
        for index, certificate in enumerate(certificates, start=1):
            number = (certificate.certificate_number or "").strip().lower()
            if not number:
                continue
            if number in seen:
                raise AppException(
                    f"Certificate {seen[number]} and Certificate {index} have "
                    "the same certificate number. Each certificate must have "
                    "a different number.",
                    status_code=422,
                )
            seen[number] = index

    def _ensure_certificate_rows(
        self,
        profile: UserProfessionalProfile,
    ) -> list[ProfessionalProfileCertificate]:
        """
        Return the profile's certificates. A profile saved before multiple
        certificates were supported keeps its single certificate on the
        profile row; it is copied here once as "Certificate 1".
        """
        certificates = self.repository.get_certificates(profile.id)
        if certificates or not (profile.certification_name or "").strip():
            return certificates

        # Two requests may arrive together (e.g. two tabs): only the first
        # one copies the certificate, the second sees the copied row.
        certificates = self.repository.lock_certificates(profile.id)
        if certificates:
            return certificates

        now = utc_now()
        certificate = self.repository.add_certificate(
            ProfessionalProfileCertificate(
                id=generate_uuid(),
                profile_id=profile.id,
                sort_order=0,
                certification_name=profile.certification_name.strip(),
                certification_level=profile.certification_level,
                issuing_organization=profile.issuing_organization,
                certificate_number=profile.certificate_number,
                electrical_authorization=profile.electrical_authorization,
                issue_date=profile.issue_date,
                expiry_date=profile.expiry_date,
                certificate_file_id=profile.certificate_file_id,
                created_at=now,
                updated_at=now,
            )
        )
        return [certificate]

    def _sync_legacy_certificate_fields(
        self,
        profile: UserProfessionalProfile,
        certificates: list[ProfessionalProfileCertificate],
    ) -> None:
        """Mirror the first certificate onto the profile row (older readers)."""
        first = certificates[0] if certificates else None
        for field in self.CERTIFICATE_FIELDS:
            setattr(profile, field, getattr(first, field) if first else None)
        if first is None:
            profile.certification_name = ""  # NOT NULL column
        profile.certificate_file_id = first.certificate_file_id if first else None
        self.db.flush()

    def _soft_delete_certificate_file(
        self,
        file_id: UUID | None,
        profile: UserProfessionalProfile,
    ) -> None:
        if file_id is None:
            return
        file_record = self.repository.get_file(
            file_id,
            profile.user_id,
            profile.id,
        )
        if file_record is not None:
            now = utc_now()
            file_record.is_deleted = True
            file_record.deleted_at = now
            file_record.updated_at = now

    def _save_certificates(
        self,
        profile: UserProfessionalProfile,
        inputs: list,
        is_new: bool = False,
    ) -> list[ProfessionalProfileCertificate]:
        """
        Replace the profile's certificates with `inputs` (form order).
        Inputs with the id of an existing certificate update it and keep
        its file; inputs without an id are new; existing certificates not
        sent any more are removed (their files soft-deleted).
        """
        self._require_different_numbers(inputs)

        # A new profile has nothing older to copy or replace.
        existing = {} if is_new else {
            certificate.id: certificate
            for certificate in self._ensure_certificate_rows(profile)
        }
        now = utc_now()
        saved: list[ProfessionalProfileCertificate] = []

        for index, data in enumerate(inputs):
            certificate = existing.pop(data.id, None) if data.id else None
            if certificate is None:
                certificate = self.repository.add_certificate(
                    ProfessionalProfileCertificate(
                        id=generate_uuid(),
                        profile_id=profile.id,
                        certification_name=data.certification_name,
                        certificate_file_id=None,
                        created_at=now,
                    )
                )
            for field in self.CERTIFICATE_FIELDS:
                setattr(certificate, field, getattr(data, field))
            certificate.sort_order = index
            certificate.updated_at = now
            saved.append(certificate)

        for removed in existing.values():
            self._soft_delete_certificate_file(
                removed.certificate_file_id,
                profile,
            )
            self.repository.delete_certificate(removed)

        self.db.flush()
        self._sync_legacy_certificate_fields(profile, saved)
        return saved

    def _update_first_certificate(
        self,
        profile: UserProfessionalProfile,
        values: dict,
    ) -> None:
        """Legacy single-certificate edit: change the first certificate."""
        certificates = self._ensure_certificate_rows(profile)
        name = (values.get("certification_name") or "").strip()

        if not certificates:
            if not name:
                raise AppException(
                    "Certification name cannot be empty.",
                    status_code=422,
                )
            certificates = [
                self.repository.add_certificate(
                    ProfessionalProfileCertificate(
                        id=generate_uuid(),
                        profile_id=profile.id,
                        sort_order=0,
                        certification_name=name,
                        created_at=utc_now(),
                    )
                )
            ]

        first = certificates[0]
        for field, value in values.items():
            if field == "certification_name":
                if not name:
                    raise AppException(
                        "Certification name cannot be empty.",
                        status_code=422,
                    )
                value = name
            setattr(first, field, value)

        if (
            first.issue_date is not None
            and first.expiry_date is not None
            and first.expiry_date < first.issue_date
        ):
            raise AppException(
                "Expiry date cannot be earlier than issue date.",
                status_code=422,
            )

        self._require_different_numbers(certificates)

        first.updated_at = utc_now()
        self.db.flush()
        self._sync_legacy_certificate_fields(profile, certificates)

    def _require_certificate_files(
        self,
        profile: UserProfessionalProfile,
    ) -> None:
        """
        Every certificate must have a valid, clean uploaded file. A profile
        without certificates ("No" to "Do you have a certificate?") passes.
        """
        certificates = self._ensure_certificate_rows(profile)

        for index, certificate in enumerate(certificates, start=1):
            file_record = (
                self.repository.get_file(
                    certificate.certificate_file_id,
                    profile.user_id,
                    profile.id,
                )
                if certificate.certificate_file_id is not None
                else None
            )
            if file_record is None:
                raise AppException(
                    f"Please upload the file for certificate {index} "
                    f"({certificate.certification_name}).",
                    status_code=422,
                )

    def _certificates_response(
        self,
        profile: UserProfessionalProfile,
        certificates: list[ProfessionalProfileCertificate],
    ) -> list[dict]:
        response = []
        for certificate in certificates:
            file_record = (
                self.repository.get_file(
                    certificate.certificate_file_id,
                    profile.user_id,
                    profile.id,
                )
                if certificate.certificate_file_id is not None
                else None
            )
            response.append(
                {
                    "id": certificate.id,
                    "sort_order": certificate.sort_order,
                    **{
                        field: getattr(certificate, field)
                        for field in self.CERTIFICATE_FIELDS
                    },
                    "certificate_file_id": (
                        file_record.id if file_record is not None else None
                    ),
                    "certificate_file_name": (
                        file_record.file_name
                        if file_record is not None
                        else None
                    ),
                }
            )
        return response

    # -----------------------------------------------------
    # RESPONSE
    # -----------------------------------------------------

    def _profile_response(
        self,
        profile: UserProfessionalProfile,
        application_type_name: str | None = None,
    ) -> dict:
        application_types = self.repository.get_profile_application_types(
            profile
        )
        application_type_names = [
            name for _, name in application_types if name
        ]
        certificates = self._ensure_certificate_rows(profile)

        return {
            "has_certificate": bool(certificates),
            "certificates": self._certificates_response(
                profile,
                certificates,
            ),
            "id": profile.id,
            "user_id": profile.user_id,
            "application_type_id": profile.application_type_id,
            "application_type_name": (
                application_type_names[0]
                if application_type_names
                else application_type_name
            ),
            "application_type_ids": [
                type_id for type_id, _ in application_types
            ],
            "application_type_names": application_type_names,

            "certification_name": profile.certification_name or None,
            "certification_level": profile.certification_level,
            "issuing_organization": profile.issuing_organization,
            "certificate_number": profile.certificate_number,
            "electrical_authorization": profile.electrical_authorization,
            "training_details": profile.training_details,
            "issue_date": profile.issue_date,
            "expiry_date": profile.expiry_date,
            "certificate_file_id": profile.certificate_file_id,

            "equipment_expertise": profile.equipment_expertise,
            "years_of_experience": profile.years_of_experience,
            "previous_organization": profile.previous_organization,
            "experience_description": profile.experience_description,

            "verification_status": profile.verification_status,
            "rejection_reason": profile.rejection_reason,
            "reviewed_by": profile.reviewed_by,
            "reviewed_at": profile.reviewed_at,
            "created_at": profile.created_at,
            "updated_at": profile.updated_at,
        }

    # -----------------------------------------------------
    # CREATE PROFILE
    # -----------------------------------------------------

    def create_profile(self, data, current_user: User):
        self._validate_site_engineer(current_user)

        existing = self.repository.get_profile_by_user(
            current_user.id
        )

        if existing:
            raise AppException(
                "Professional profile already exists. Please update your existing profile.",
                status_code=409,
            )

        application_type_ids = self._validate_application_types(
            data.application_type_ids
        )

        now = utc_now()

        profile = UserProfessionalProfile(
            id=generate_uuid(),
            user_id=current_user.id,
            # First selected type; all types live in the link table.
            application_type_id=application_type_ids[0],

            # Certificate columns mirror the first certificate (the rest
            # are set below with the certificates).
            certification_name=(
                data.certificates[0].certification_name
                if data.certificates
                else ""
            ),
            training_details=data.training_details,
            certificate_file_id=None,

            equipment_expertise=data.equipment_expertise,
            years_of_experience=data.years_of_experience,
            previous_organization=data.previous_organization,
            experience_description=data.experience_description,

            verification_status="DRAFT",
            rejection_reason=None,
            reviewed_by=None,
            reviewed_at=None,
            created_at=now,
            updated_at=now,
        )

        profile = self.repository.create_profile(profile)

        self.repository.set_profile_application_types(
            profile.id,
            application_type_ids,
        )

        self._save_certificates(
            profile,
            data.certificates or [],
            is_new=True,
        )

        response = self._profile_response(profile)
        # Commit before replying: get_db commits only after the reply is
        # sent, and the form uploads the certificate files right away.
        self.db.commit()
        return response

    # -----------------------------------------------------
    # GET PROFILE
    # -----------------------------------------------------

    def get_profile(self, current_user: User):
        self._validate_site_engineer(current_user)

        record = self.repository.get_profile_by_user(
            current_user.id
        )

        if record is None:
            return None

        profile, application_type_name = record

        return self._profile_response(
            profile,
            application_type_name,
        )

    # -----------------------------------------------------
    # LIST PROFILES
    # -----------------------------------------------------

    def get_profiles(self, current_user: User):
        self._validate_site_engineer(current_user)

        records = self.repository.get_profiles(current_user.id)

        return [
            self._profile_response(
                profile,
                application_type_name,
            )
            for profile, application_type_name in records
        ]

    # -----------------------------------------------------
    # UPDATE PROFILE
    # -----------------------------------------------------

    def update_profile(
        self,
        profile_id: UUID,
        data,
        current_user: User,
    ):
        self._validate_site_engineer(current_user)

        profile = self.repository.get_profile(
            profile_id,
            current_user.id,
        )

        if profile is None:
            raise AppException(
                "Professional profile not found.",
                status_code=404,
            )

        # PENDING profiles are locked while the Admin reviews them.
        # VERIFIED profiles may be updated (e.g. renewing an expiring
        # certificate); the change sends them back to DRAFT so the
        # Admin must verify them again (AUTH-10).
        if profile.verification_status not in {
            "DRAFT",
            "REJECTED",
            "VERIFIED",
        }:
            raise AppException(
                "Professional details cannot be edited while they are "
                "pending Admin review.",
                status_code=409,
            )

        update_data = data.model_dump(exclude_unset=True)

        # Multi-select skills are stored in the link table, not on the row.
        update_data.pop("application_type_ids", None)
        update_data.pop("application_type_id", None)

        # Certificates live in their own table (several per profile); the
        # profile's certificate columns only mirror the first one.
        update_data.pop("has_certificate", None)
        update_data.pop("certificates", None)
        legacy_certificate_data = {
            field: update_data.pop(field)
            for field in self.CERTIFICATE_FIELDS
            if field in update_data
        }
        certificates_sent = (
            "has_certificate" in data.model_fields_set
            or "certificates" in data.model_fields_set
        )

        new_application_type_ids = None
        if (
            "application_type_ids" in data.model_fields_set
            or "application_type_id" in data.model_fields_set
        ):
            new_application_type_ids = self._validate_application_types(
                data.application_type_ids
            )
            update_data["application_type_id"] = new_application_type_ids[0]

        if certificates_sent:
            self._save_certificates(profile, data.certificates or [])
        elif legacy_certificate_data:
            # Older clients edit the single (first) certificate only.
            self._update_first_certificate(profile, legacy_certificate_data)

        update_data["updated_at"] = utc_now()

        if profile.verification_status in {"REJECTED", "VERIFIED"}:
            update_data["verification_status"] = "DRAFT"
            update_data["rejection_reason"] = None
            update_data["reviewed_by"] = None
            update_data["reviewed_at"] = None

        profile = self.repository.update_profile(
            profile,
            update_data,
        )

        if new_application_type_ids is not None:
            self.repository.set_profile_application_types(
                profile.id,
                new_application_type_ids,
            )

        response = self._profile_response(profile)
        # Commit before replying: get_db commits only after the reply is
        # sent, and the form uploads the certificate files right away.
        self.db.commit()
        return response

    # -----------------------------------------------------
    # CERTIFICATE VALIDATION
    # -----------------------------------------------------

    def _validate_certificate(
        self,
        file_name: str,
        content_type: str | None,
        content: bytes,
    ) -> str:

        safe_name = Path(
            file_name.replace("\\", "/")
        ).name

        if not safe_name:
            raise AppException(
                "A valid certificate filename is required.",
                status_code=400,
            )

        if not content:
            raise AppException(
                "Uploaded certificate is empty.",
                status_code=400,
            )

        validate_upload_bytes(
            self.db,
            file_name=safe_name,
            content_type=content_type,
            content=content,
            category_key="CERTIFICATE",
        )
        extension = Path(safe_name).suffix.lower()

        if extension == ".pdf" and not content.startswith(b"%PDF-"):
            raise AppException(
                "Invalid PDF certificate.",
                status_code=415,
            )

        if extension in {".jpg", ".jpeg"} and not content.startswith(
            b"\xff\xd8\xff"
        ):
            raise AppException(
                "Invalid JPEG certificate.",
                status_code=415,
            )

        if extension == ".png" and not content.startswith(
            b"\x89PNG\r\n\x1a\n"
        ):
            raise AppException(
                "Invalid PNG certificate.",
                status_code=415,
            )

        return EXTENSION_MIME_TYPES[extension]

    # -----------------------------------------------------
    # UPLOAD CERTIFICATE
    # -----------------------------------------------------

    def _get_uploadable_profile(
        self,
        profile_id: UUID,
        current_user: User,
    ) -> UserProfessionalProfile:
        self._validate_site_engineer(current_user)

        profile = self.repository.get_profile(
            profile_id,
            current_user.id,
        )

        if profile is None:
            raise AppException(
                "Professional profile not found.",
                status_code=404,
            )

        if profile.verification_status not in {
            "DRAFT",
            "REJECTED",
        }:
            raise AppException(
                "Certificate cannot be changed after submission.",
                status_code=409,
            )

        return profile

    def upload_certificate_file(
        self,
        profile_id: UUID,
        certificate_id: UUID,
        file_name: str,
        content_type: str | None,
        content: bytes,
        current_user: User,
    ):
        """Upload (or replace) the file of one certificate on the profile."""
        profile = self._get_uploadable_profile(profile_id, current_user)
        self._ensure_certificate_rows(profile)

        certificate = self.repository.get_certificate(
            certificate_id,
            profile.id,
        )
        if certificate is None:
            raise AppException(
                "Certificate not found.",
                status_code=404,
            )

        return self._store_certificate_file(
            profile=profile,
            certificate=certificate,
            file_name=file_name,
            content_type=content_type,
            content=content,
            current_user=current_user,
        )

    def upload_certificate(
        self,
        profile_id: UUID,
        file_name: str,
        content_type: str | None,
        content: bytes,
        current_user: User,
    ):
        """
        Older single-certificate endpoint: the file goes to the first
        certificate (or onto the profile row if it has no certificates).
        """
        profile = self._get_uploadable_profile(profile_id, current_user)
        certificates = self._ensure_certificate_rows(profile)

        return self._store_certificate_file(
            profile=profile,
            certificate=certificates[0] if certificates else None,
            file_name=file_name,
            content_type=content_type,
            content=content,
            current_user=current_user,
        )

    def _store_certificate_file(
        self,
        profile: UserProfessionalProfile,
        certificate: ProfessionalProfileCertificate | None,
        file_name: str,
        content_type: str | None,
        content: bytes,
        current_user: User,
    ):
        # A new upload replaces the previous file (e.g. after an Admin
        # rejection or when renewing an expired certificate).
        previous_file_id = (
            certificate.certificate_file_id
            if certificate is not None
            else profile.certificate_file_id
        )
        previous_file = None
        if previous_file_id is not None:
            previous_file = self.repository.get_file(
                previous_file_id,
                current_user.id,
                profile.id,
            )

        actual_type = self._validate_certificate(
            file_name,
            content_type,
            content,
        )

        safe_name = Path(
            file_name.replace("\\", "/")
        ).name

        file_id = generate_uuid()

        storage_path = (
            f"user_competencies/{current_user.id}/"
            f"{profile.id}/{uuid4()}_{safe_name}"
        )

        uploaded_to_storage = False

        try:
            self.minio.upload_file(
                storage_path,
                content,
                actual_type,
            )

            uploaded_to_storage = True

            file_record = FileMetadataService.record_upload(
                self.db,
                parent_type=FileParentType.USER_COMPETENCIES,
                parent_id=profile.id,
                purpose=FilePurpose.COMPETENCY_CERTIFICATE.value,
                file_name=safe_name,
                mime_type=actual_type,
                file_size=len(content),
                storage_path=storage_path,
                uploaded_by=current_user.id,
                file_id=file_id,
                scan_status="CLEAN",
                scan_sha256=hashlib.sha256(content).hexdigest(),
            )

            self.db.flush()

            if certificate is not None:
                certificate.certificate_file_id = file_record.id
                certificate.updated_at = utc_now()
                self.db.flush()
                self._sync_legacy_certificate_fields(
                    profile,
                    self.repository.get_certificates(profile.id),
                )
            else:
                profile.certificate_file_id = file_record.id
            profile.updated_at = utc_now()

            # Soft-delete the replaced certificate record. The stored object
            # is kept so the previously reviewed evidence stays traceable.
            if previous_file is not None:
                previous_file.is_deleted = True
                previous_file.deleted_at = utc_now()
                previous_file.updated_at = utc_now()

            self.db.flush()

            return {
                "profile_id": profile.id,
                "certificate_id": (
                    certificate.id if certificate is not None else None
                ),
                "certificate_file_id": file_record.id,
                "file_name": file_record.file_name,
                "verification_status": profile.verification_status,
                "message": "Certificate uploaded successfully.",
            }

        except Exception:
            self.db.rollback()

            if uploaded_to_storage:
                try:
                    self.minio.delete_file(storage_path)
                except Exception:
                    logger.exception(
                        "Failed to clean up professional profile certificate "
                        "after upload error. path=%s",
                        storage_path,
                    )

            raise

    # -----------------------------------------------------
    # SUBMIT PROFILE
    # -----------------------------------------------------

    def submit_profile(
        self,
        profile_id: UUID,
        current_user: User,
    ):
        self._validate_site_engineer(current_user)

        profile = self.repository.get_profile(
            profile_id,
            current_user.id,
        )

        if profile is None:
            raise AppException(
                "Professional profile not found.",
                status_code=404,
            )

        if profile.verification_status not in {
            "DRAFT",
            "REJECTED",
        }:
            raise AppException(
                "This professional profile has already been submitted.",
                status_code=409,
            )

        # Each certificate needs its uploaded file; a profile without
        # certificates ("No" to "Do you have a certificate?") may submit.
        self._require_certificate_files(profile)
        self._require_different_numbers(
            self.repository.get_certificates(profile.id)
        )

        profile.verification_status = "PENDING"
        profile.rejection_reason = None
        profile.reviewed_by = None
        profile.reviewed_at = None
        profile.updated_at = utc_now()

        self.db.flush()

        # Notify all active Admin and Super Admin users in the same transaction.
        admin_role_ids = [
            role.id
            for role in self.db.query(Role)
            .filter(Role.is_deleted.is_(False))
            .all()
            if normalize_name(role.name) in {"ADMIN", "SUPER_ADMIN"}
        ]

        admin_users = []
        if admin_role_ids:
            admin_users = (
                self.db.query(User)
                .filter(
                    User.role_id.in_(admin_role_ids),
                    User.is_active.is_(True),
                    User.is_deleted.is_(False),
                )
                .all()
            )

        engineer_name = (
            getattr(current_user, "name", None)
            or f"{current_user.first_name} {current_user.last_name}".strip()
        )

        for admin_user in admin_users:
            NotificationService.create_in_transaction(
                self.db,
                recipient_user_id=admin_user.id,
                actor_user_id=current_user.id,
                ticket_id=None,
                notification_type="PROFESSIONAL_PROFILE_SUBMITTED",
                title="Professional details submitted for approval",
                message=(
                    f"{engineer_name} submitted professional competencies "
                    "and certifications for your review."
                ),
                metadata_json={
                    "profile_id": str(profile.id),
                    "user_id": str(current_user.id),
                    "target": "professional_profile_review",
                },
                created_at=utc_now(),
            )

        return {
            "id": profile.id,
            "verification_status": profile.verification_status,
            "message": "Professional profile submitted successfully for review.",
        }

    # -----------------------------------------------------
    # DELETE PROFILE
    # -----------------------------------------------------

    def delete_profile(
        self,
        profile_id: UUID,
        current_user: User,
    ):
        self._validate_site_engineer(current_user)

        profile = self.repository.get_profile(
            profile_id,
            current_user.id,
        )

        if profile is None:
            raise AppException(
                "Professional profile not found.",
                status_code=404,
            )

        if profile.verification_status not in {
            "DRAFT",
            "REJECTED",
        }:
            raise AppException(
                "Only draft or rejected profiles can be deleted.",
                status_code=409,
            )

        file_ids = {
            certificate.certificate_file_id
            for certificate in self.repository.get_certificates(profile.id)
            if certificate.certificate_file_id is not None
        }
        if profile.certificate_file_id:
            file_ids.add(profile.certificate_file_id)

        for file_id in file_ids:
            file_record = self.repository.get_file(
                file_id,
                current_user.id,
                profile.id,
            )

            if file_record:
                file_record.is_deleted = True
                file_record.deleted_at = utc_now()
                file_record.updated_at = utc_now()

                try:
                    self.minio.delete_file(
                        file_record.storage_path
                    )
                except Exception:
                    logger.exception(
                        "Failed to delete certificate from MinIO. "
                        "file_id=%s",
                        file_record.id,
                    )

        self.repository.delete_profile(profile)

        return {
            "message": "Professional profile deleted successfully."
        }

    # =====================================================
    # ST-056 - ADMIN REVIEW OF PROFESSIONAL PROFILE
    # =====================================================

    def _validate_admin(self, current_user: User, permission_name: str) -> None:
        from app.core.access import has_permission

        if not has_permission(self.db, current_user, permission_name):
            raise AppException(
                "You do not have permission to review professional details.",
                status_code=403,
            )

    def _get_engineer(self, user_id: UUID) -> User:
        engineer = (
            self.db.query(User)
            .filter(
                User.id == user_id,
                User.is_deleted.is_(False),
            )
            .first()
        )

        if engineer is None:
            raise AppException(
                "User not found.",
                status_code=404,
            )

        return engineer

    @staticmethod
    def _display_name(user: User | None) -> str | None:
        if user is None:
            return None
        full_name = (
            f"{user.first_name or ''} {user.last_name or ''}"
        ).strip()
        return full_name or user.email

    def _get_profile_record_for_user(self, user_id: UUID):
        record = self.repository.get_profile_by_user(user_id)

        if record is None:
            raise AppException(
                "This user has not added professional details yet.",
                status_code=404,
            )

        return record

    def get_profile_for_admin(
        self,
        user_id: UUID,
        current_user: User,
    ):
        from app.modules.competencies.eligibility import (
            get_competency_checks,
        )

        self._validate_admin(current_user, "USERS_PROFESSIONAL_PROFILE_VIEW")
        engineer = self._get_engineer(user_id)

        profile, application_type_name = self._get_profile_record_for_user(
            user_id
        )

        certificate_file_name = None
        if profile.certificate_file_id:
            file_record = self.repository.get_file(
                profile.certificate_file_id,
                profile.user_id,
                profile.id,
            )
            if file_record is not None:
                certificate_file_name = file_record.file_name

        reviewer = None
        if profile.reviewed_by:
            reviewer = (
                self.db.query(User)
                .filter(User.id == profile.reviewed_by)
                .first()
            )

        check = get_competency_checks(
            self.db,
            [user_id],
            None,
        )[user_id]

        response = self._profile_response(profile, application_type_name)
        response.update(
            {
                "engineer_name": self._display_name(engineer),
                "engineer_email": engineer.email,
                "certificate_file_name": certificate_file_name,
                "reviewed_by_name": self._display_name(reviewer),
                "competency_status": check.status,
                "competency_label": check.label,
            }
        )
        return response

    def get_certificate_for_admin(
        self,
        user_id: UUID,
        current_user: User,
    ) -> tuple[bytes, str, str]:
        self._validate_admin(current_user, "USERS_PROFESSIONAL_CERTIFICATE_VIEW")
        self._get_engineer(user_id)

        profile, _ = self._get_profile_record_for_user(user_id)

        if profile.certificate_file_id is None:
            raise AppException(
                "No certificate has been uploaded.",
                status_code=404,
            )

        file_record = self.repository.get_file(
            profile.certificate_file_id,
            profile.user_id,
            profile.id,
        )

        if file_record is None:
            raise AppException(
                "Certificate file not found.",
                status_code=404,
            )

        content = self.minio.download_file(file_record.storage_path)

        return (
            content,
            file_record.mime_type or "application/octet-stream",
            file_record.file_name,
        )

    def get_certificate_file_for_admin(
        self,
        user_id: UUID,
        certificate_id: UUID,
        current_user: User,
    ) -> tuple[bytes, str, str]:
        """Admin: the uploaded file of one certificate, for View/Download."""
        self._validate_admin(current_user, "USERS_PROFESSIONAL_CERTIFICATE_FILE_VIEW")
        self._get_engineer(user_id)

        profile, _ = self._get_profile_record_for_user(user_id)
        self._ensure_certificate_rows(profile)

        certificate = self.repository.get_certificate(
            certificate_id,
            profile.id,
        )
        file_record = (
            self.repository.get_file(
                certificate.certificate_file_id,
                profile.user_id,
                profile.id,
            )
            if certificate is not None
            and certificate.certificate_file_id is not None
            else None
        )

        if file_record is None:
            raise AppException(
                "Certificate file not found.",
                status_code=404,
            )

        content = self.minio.download_file(file_record.storage_path)

        return (
            content,
            file_record.mime_type or "application/octet-stream",
            file_record.file_name,
        )

    def review_profile(
        self,
        user_id: UUID,
        decision: str,
        reason: str | None,
        current_user: User,
    ):
        from app.modules.audit_logs.enums import OperationType
        from app.modules.audit_logs.service import ApplicationLogService

        self._validate_admin(current_user, "USERS_PROFESSIONAL_PROFILE_REVIEW_CREATE")
        engineer = self._get_engineer(user_id)

        profile, application_type_name = self._get_profile_record_for_user(
            user_id
        )

        if profile.verification_status != "PENDING":
            raise AppException(
                "Only professional details pending approval can be reviewed.",
                status_code=409,
            )

        verified = decision == "VERIFY"

        if verified:
            # Every certificate must have its valid uploaded file.
            self._require_certificate_files(profile)

        elif not (reason or "").strip():
            raise AppException(
                "A rejection reason is required.",
                status_code=422,
            )

        previous_status = profile.verification_status
        now = utc_now()

        profile.verification_status = "VERIFIED" if verified else "REJECTED"
        profile.rejection_reason = None if verified else reason.strip()
        profile.reviewed_by = current_user.id
        profile.reviewed_at = now
        profile.updated_at = now

        self.db.flush()

        admin_name = self._display_name(current_user) or "Admin"
        application_type_names = [
            name
            for _, name in self.repository.get_profile_application_types(
                profile
            )
            if name
        ]
        competency = (
            ", ".join(application_type_names)
            or application_type_name
            or "your application type"
        )

        if verified:
            title = "Professional details verified"
            message = (
                f"{admin_name} verified your professional competency for "
                f"{competency}. "
                + (
                    "You can now be assigned matching tickets."
                    if (profile.certification_name or "").strip()
                    else "Add a certificate to be assigned tickets."
                )
            )
        else:
            title = "Professional details rejected"
            message = (
                f"{admin_name} rejected your professional details. "
                f"Reason: {profile.rejection_reason}"
            )

        NotificationService.create_in_transaction(
            self.db,
            recipient_user_id=engineer.id,
            actor_user_id=current_user.id,
            ticket_id=None,
            notification_type=(
                "PROFESSIONAL_PROFILE_VERIFIED"
                if verified
                else "PROFESSIONAL_PROFILE_REJECTED"
            ),
            title=title,
            message=message,
            metadata_json={
                "profile_id": str(profile.id),
                "user_id": str(engineer.id),
                "target": "professional_profile",
            },
            created_at=now,
        )

        previous_value = json.dumps(
            {"verification_status": previous_status}
        )
        latest_value = json.dumps(
            {
                "verification_status": profile.verification_status,
                "rejection_reason": profile.rejection_reason,
            }
        )

        ApplicationLogService(self.db).save_log(
            message=(
                f"Professional profile of {engineer.email} "
                f"{'verified' if verified else 'rejected'} by "
                f"{current_user.email}"
                + (
                    ""
                    if verified
                    else f". Reason: {profile.rejection_reason}"
                )
            ),
            user_name=current_user.email,
            operation=OperationType.UPDATE,
            module="USER_MANAGEMENT",
            entity_type="USER_PROFESSIONAL_PROFILE",
            entity_id=profile.id,
            previous_value=previous_value,
            latest_value=latest_value,
            changes=calculate_changes(previous_value, latest_value),
        )

        return {
            "id": profile.id,
            "user_id": profile.user_id,
            "verification_status": profile.verification_status,
            "rejection_reason": profile.rejection_reason,
            "reviewed_by": profile.reviewed_by,
            "reviewed_at": profile.reviewed_at,
            "message": (
                "Professional details verified successfully."
                if verified
                else "Professional details rejected."
            ),
        }