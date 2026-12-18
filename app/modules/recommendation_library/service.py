from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.modules.clients.models import Client
from app.modules.configuration.models import DropdownOption
from app.modules.configuration_versioning.service import ConfigVersionService
from app.modules.recommendation_library.models import (
    ApplicationDefectClassMapping,
    RecommendationLibraryEntry,
)
from app.modules.recommendation_library.schemas import (
    RecommendationLibraryCreate,
    RecommendationLibraryUpdate,
)
from app.modules.recommendation_library.templating import (
    extract_placeholders,
    placeholder_catalog,
    resolve_template,
)
from app.modules.severity_configuration.models import DefectClass
from app.modules.users.models import User

ENTITY_TYPE = "RECOMMENDATION_LIBRARY_ENTRY"

# Normal is not an actionable defect. It is included in the Recommendation
# Library only to support routine-condition guidance at Advisory severity.
NORMAL_AI_KEY = "normal"
NORMAL_GUIDANCE_SEVERITY = "advisory"


class RecommendationLibraryService:
    """ST-030 business rules for application-scoped approved recommendations."""

    def __init__(self, db: Session):
        self.db = db
        self.version_service = ConfigVersionService(db)

    def _active_application_type(self, application_type_id: UUID) -> DropdownOption:
        option = self.db.scalar(
            select(DropdownOption).where(
                DropdownOption.id == application_type_id,
                DropdownOption.dropdown_key == "application_type",
                DropdownOption.is_active.is_(True),
            )
        )
        if option is None:
            raise HTTPException(
                status_code=422,
                detail="application_type_id must reference an active application type from /api/config/application-types.",
            )
        return option

    def _application_type_from_legacy_label(self, application_type: str) -> DropdownOption:
        option = self.db.scalar(
            select(DropdownOption).where(
                DropdownOption.dropdown_key == "application_type",
                func.lower(DropdownOption.value) == application_type.strip().lower(),
                DropdownOption.is_active.is_(True),
            )
        )
        if option is None:
            raise HTTPException(
                status_code=422,
                detail=f"'{application_type}' is not an active application type.",
            )
        return option

    def _active_mapping(
        self,
        application_type_id: UUID,
        defect_class_id: UUID,
        *,
        require_recommendable: bool = True,
        allow_normal_guidance: bool = False,
    ) -> tuple[ApplicationDefectClassMapping, DefectClass]:
        mapping = self.db.scalar(
            select(ApplicationDefectClassMapping).where(
                ApplicationDefectClassMapping.application_type_id == application_type_id,
                ApplicationDefectClassMapping.defect_class_id == defect_class_id,
                ApplicationDefectClassMapping.is_active.is_(True),
            )
        )
        if mapping is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "This failure mode is not mapped to the selected application type. "
                    "Only explicitly mapped application/failure-mode combinations can be used."
                ),
            )

        defect = self.db.scalar(
            select(DefectClass).where(
                DefectClass.id == defect_class_id,
                DefectClass.is_active.is_(True),
            )
        )
        if defect is None:
            raise HTTPException(
                status_code=422,
                detail="The selected defect class does not exist or is inactive.",
            )

        is_normal_guidance = (
            allow_normal_guidance
            and (defect.ai_key or "").strip().lower() == NORMAL_AI_KEY
        )
        if (
            require_recommendable
            and not mapping.is_recommendable
            and not is_normal_guidance
        ):
            raise HTTPException(
                status_code=422,
                detail="This application classification is not an actionable failure mode and cannot have a recommendation.",
            )
        return mapping, defect

    def get_application_defect_info(
        self,
        *,
        application_type_id: UUID | None = None,
        application_type: str | None = None,
        defect_class_id: UUID,
        require_recommendable: bool = False,
    ) -> dict:
        """Resolve effective label/severity for an app-specific AI class.

        `application_type` supports existing Inspection records that store the
        configured display value. New recommendation APIs use application_type_id.
        """
        app = (
            self._active_application_type(application_type_id)
            if application_type_id is not None
            else self._application_type_from_legacy_label(application_type or "")
        )
        mapping, defect = self._active_mapping(
            app.id,
            defect_class_id,
            require_recommendable=require_recommendable,
        )
        effective_default_severity = self._active_severity(
            mapping.default_severity_override or defect.default_severity
        )
        return {
            "application_type_id": app.id,
            "application_type": app.value,
            "defect_class_id": defect.id,
            "ai_key": defect.ai_key,
            "display_label": mapping.display_label_override or defect.display_label,
            "default_severity": effective_default_severity,
            "is_recommendable": mapping.is_recommendable,
        }

    def list_defect_classes_for_application(self, application_type_id: UUID) -> list[dict]:
        self._active_application_type(application_type_id)
        rows = self.db.execute(
            select(ApplicationDefectClassMapping, DefectClass)
            .join(DefectClass, DefectClass.id == ApplicationDefectClassMapping.defect_class_id)
            .where(
                ApplicationDefectClassMapping.application_type_id == application_type_id,
                ApplicationDefectClassMapping.is_active.is_(True),
                or_(
                    ApplicationDefectClassMapping.is_recommendable.is_(True),
                    func.lower(DefectClass.ai_key) == NORMAL_AI_KEY,
                ),
                DefectClass.is_active.is_(True),
            )
            .order_by(DefectClass.sort_order.asc(), DefectClass.display_label.asc())
        ).all()
        return [
            {
                "id": defect.id,
                "ai_key": defect.ai_key,
                "display_label": mapping.display_label_override or defect.display_label,
                "default_severity": self._active_severity(
                    mapping.default_severity_override or defect.default_severity
                ),
                "sort_order": defect.sort_order,
                "is_active": defect.is_active,
                "is_recommendable": mapping.is_recommendable,
            }
            for mapping, defect in rows
        ]

    def _active_severity(self, severity: str) -> str:
        option = self.db.scalar(
            select(DropdownOption).where(
                DropdownOption.dropdown_key == "severity",
                func.lower(DropdownOption.value) == severity.strip().lower(),
                DropdownOption.is_active.is_(True),
            )
        )
        if option is None:
            raise HTTPException(
                status_code=422,
                detail=f"'{severity}' is not an active severity option in configuration.",
            )
        return option.value

    def _validate_customer(self, customer_id: UUID | None) -> Client | None:
        if customer_id is None:
            return None
        customer = self.db.get(Client, customer_id)
        if (
            customer is None
            or customer.is_deleted
            or str(customer.status or "").strip().lower() != "active"
        ):
            raise HTTPException(status_code=404, detail="Customer/client not found or inactive.")
        return customer

    def _validate_dimensions(
        self,
        *,
        application_type_id: UUID | None = None,
        application_type: str | None = None,
        defect_class_id: UUID,
        severity: str,
        customer_id: UUID | None,
    ) -> tuple[DropdownOption, ApplicationDefectClassMapping, DefectClass, str, Client | None]:
        if application_type_id is not None:
            app = self._active_application_type(application_type_id)
        elif application_type:
            app = self._application_type_from_legacy_label(application_type)
        else:
            raise HTTPException(status_code=422, detail="application_type_id is required.")

        mapping, defect = self._active_mapping(
            app.id,
            defect_class_id,
            require_recommendable=True,
            allow_normal_guidance=True,
        )
        severity_value = self._active_severity(severity)

        # Normal is a non-actionable condition. Permit a library entry only for
        # routine monitoring at Advisory severity; do not permit repair guidance
        # or other severity levels for Normal.
        if (
            (defect.ai_key or "").strip().lower() == NORMAL_AI_KEY
            and severity_value.strip().lower() != NORMAL_GUIDANCE_SEVERITY
        ):
            raise HTTPException(
                status_code=422,
                detail="Normal-condition guidance can only use Advisory severity.",
            )

        customer = self._validate_customer(customer_id)
        return app, mapping, defect, severity_value, customer

    def _assert_default_available(
        self,
        *,
        application_type_id: UUID,
        defect_class_id: UUID,
        severity: str,
        customer_id: UUID | None,
        exclude_id: UUID | None = None,
    ) -> None:
        conditions = [
            RecommendationLibraryEntry.application_type_id == application_type_id,
            RecommendationLibraryEntry.defect_class_id == defect_class_id,
            func.lower(RecommendationLibraryEntry.severity) == severity.lower(),
            RecommendationLibraryEntry.is_active.is_(True),
            RecommendationLibraryEntry.is_deleted.is_(False),
            RecommendationLibraryEntry.is_default.is_(True),
        ]
        conditions.append(
            RecommendationLibraryEntry.customer_id.is_(None)
            if customer_id is None
            else RecommendationLibraryEntry.customer_id == customer_id
        )
        if exclude_id is not None:
            conditions.append(RecommendationLibraryEntry.id != exclude_id)
        existing = self.db.scalar(
            select(RecommendationLibraryEntry.id).where(*conditions).limit(1)
        )
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "An active default recommendation already exists for this "
                    "application, failure mode, severity and customer scope."
                ),
            )

    def _serialize(self, entry: RecommendationLibraryEntry) -> dict:
        app = self.db.get(DropdownOption, entry.application_type_id)
        defect = self.db.get(DefectClass, entry.defect_class_id)
        mapping = self.db.scalar(
            select(ApplicationDefectClassMapping).where(
                ApplicationDefectClassMapping.application_type_id == entry.application_type_id,
                ApplicationDefectClassMapping.defect_class_id == entry.defect_class_id,
            )
        )
        customer = self.db.get(Client, entry.customer_id) if entry.customer_id else None
        return {
            "id": entry.id,
            "application_type_id": entry.application_type_id,
            "application_type": app.value if app else "",
            "defect_class_id": entry.defect_class_id,
            "defect_class_ai_key": defect.ai_key if defect else "",
            "defect_class_label": (
                (mapping.display_label_override if mapping else None)
                or (defect.display_label if defect else "")
            ),
            "severity": entry.severity,
            "customer_id": entry.customer_id,
            "customer_name": customer.name if customer and not customer.is_deleted else None,
            "title": entry.title,
            "recommendation_text": entry.recommendation_text,
            "placeholders": extract_placeholders(entry.recommendation_text),
            "is_default": entry.is_default,
            "is_active": entry.is_active,
            "is_deleted": entry.is_deleted,
            "version": entry.version,
            "created_by": entry.created_by,
            "updated_by": entry.updated_by,
            "created_at": entry.created_at,
            "updated_at": entry.updated_at,
        }

    def list_entries(
        self,
        *,
        application_type_id: UUID | None = None,
        defect_class_id: UUID | None = None,
        severity: str | None = None,
        customer_id: UUID | None = None,
        include_inactive: bool = False,
        skip: int = 0,
        limit: int = 100,
    ) -> dict:
        # Deleted entries are never included, even when inactive entries are requested.
        conditions = [RecommendationLibraryEntry.is_deleted.is_(False)]
        if application_type_id is not None:
            conditions.append(RecommendationLibraryEntry.application_type_id == application_type_id)
        if defect_class_id is not None:
            conditions.append(RecommendationLibraryEntry.defect_class_id == defect_class_id)
        if severity:
            conditions.append(func.lower(RecommendationLibraryEntry.severity) == severity.strip().lower())
        if customer_id is not None:
            conditions.append(
                or_(
                    RecommendationLibraryEntry.customer_id.is_(None),
                    RecommendationLibraryEntry.customer_id == customer_id,
                )
            )
        if not include_inactive:
            conditions.append(RecommendationLibraryEntry.is_active.is_(True))

        count = int(
            self.db.scalar(
                select(func.count()).select_from(RecommendationLibraryEntry).where(*conditions)
            )
            or 0
        )
        rows = self.db.scalars(
            select(RecommendationLibraryEntry)
            .where(*conditions)
            .order_by(
                RecommendationLibraryEntry.application_type_id,
                RecommendationLibraryEntry.severity,
                RecommendationLibraryEntry.title,
            )
            .offset(skip)
            .limit(limit)
        ).all()
        return {
            "items": [self._serialize(row) for row in rows],
            "total": count,
            "skip": skip,
            "limit": limit,
        }

    def get_entry(self, entry_id: UUID) -> dict:
        entry = self.db.get(RecommendationLibraryEntry, entry_id)
        if entry is None or entry.is_deleted:
            raise HTTPException(status_code=404, detail="Recommendation entry not found.")
        return self._serialize(entry)

    def create_entry(
        self,
        data: RecommendationLibraryCreate,
        current_user: User,
    ) -> dict:
        app, mapping, defect, severity_value, _customer = self._validate_dimensions(
            application_type_id=data.application_type_id,
            defect_class_id=data.defect_class_id,
            severity=data.severity,
            customer_id=data.customer_id,
        )
        if data.is_active and data.is_default:
            self._assert_default_available(
                application_type_id=app.id,
                defect_class_id=defect.id,
                severity=severity_value,
                customer_id=data.customer_id,
            )

        now = utc_now()
        entry = RecommendationLibraryEntry(
            application_type_id=app.id,
            defect_class_id=defect.id,
            severity=severity_value,
            customer_id=data.customer_id,
            title=data.title,
            recommendation_text=data.recommendation_text,
            is_default=data.is_default,
            is_active=data.is_active,
            created_by=current_user.id,
            updated_by=current_user.id,
            created_at=now,
            updated_at=now,
        )
        try:
            self.db.add(entry)
            self.db.flush()
            self.version_service.record_initial_version(
                ENTITY_TYPE, entry, current_user=current_user
            )
            self.db.commit()
            self.db.refresh(entry)
            return self._serialize(entry)
        except HTTPException:
            self.db.rollback()
            raise
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(status_code=409, detail="Recommendation conflicts with an existing entry.") from exc
        except Exception:
            self.db.rollback()
            raise

    def update_entry(
        self,
        entry_id: UUID,
        data: RecommendationLibraryUpdate,
        current_user: User,
    ) -> dict:
        try:
            entry = self.version_service.lock_entity_for_update(ENTITY_TYPE, entry_id)
            if entry.is_deleted:
                raise HTTPException(status_code=404, detail="Recommendation entry not found.")
            self.version_service.ensure_baseline_for_existing(ENTITY_TYPE, entry)
            previous = self.version_service.create_snapshot(ENTITY_TYPE, entry)
            app, mapping, defect, severity_value, _customer = self._validate_dimensions(
                application_type_id=data.application_type_id,
                defect_class_id=data.defect_class_id,
                severity=data.severity,
                customer_id=data.customer_id,
            )
            if data.is_active and data.is_default:
                self._assert_default_available(
                    application_type_id=app.id,
                    defect_class_id=defect.id,
                    severity=severity_value,
                    customer_id=data.customer_id,
                    exclude_id=entry.id,
                )

            entry.application_type_id = app.id
            entry.defect_class_id = defect.id
            entry.severity = severity_value
            entry.customer_id = data.customer_id
            entry.title = data.title
            entry.recommendation_text = data.recommendation_text
            entry.is_default = data.is_default
            entry.is_active = data.is_active
            entry.updated_by = current_user.id
            entry.updated_at = utc_now()
            self.db.flush()
            self.version_service.record_updated_version(
                ENTITY_TYPE, entry, previous, current_user=current_user
            )
            self.db.commit()
            self.db.refresh(entry)
            return self._serialize(entry)
        except HTTPException:
            self.db.rollback()
            raise
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(status_code=409, detail="Recommendation conflicts with an existing entry.") from exc
        except Exception:
            self.db.rollback()
            raise

    def update_status(
        self,
        entry_id: UUID,
        is_active: bool,
        current_user: User,
    ) -> dict:
        try:
            entry = self.version_service.lock_entity_for_update(ENTITY_TYPE, entry_id)
            if entry.is_deleted:
                raise HTTPException(status_code=404, detail="Recommendation entry not found.")
            self.version_service.ensure_baseline_for_existing(ENTITY_TYPE, entry)
            previous = self.version_service.create_snapshot(ENTITY_TYPE, entry)
            if is_active:
                self._validate_dimensions(
                    application_type_id=entry.application_type_id,
                    defect_class_id=entry.defect_class_id,
                    severity=entry.severity,
                    customer_id=entry.customer_id,
                )
                if entry.is_default:
                    self._assert_default_available(
                        application_type_id=entry.application_type_id,
                        defect_class_id=entry.defect_class_id,
                        severity=entry.severity,
                        customer_id=entry.customer_id,
                        exclude_id=entry.id,
                    )
            entry.is_active = is_active
            entry.updated_by = current_user.id
            entry.updated_at = utc_now()
            self.db.flush()
            self.version_service.record_updated_version(
                ENTITY_TYPE, entry, previous, current_user=current_user
            )
            self.db.commit()
            self.db.refresh(entry)
            return self._serialize(entry)
        except HTTPException:
            self.db.rollback()
            raise
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(status_code=409, detail="Recommendation status conflicts with existing configuration.") from exc
        except Exception:
            self.db.rollback()
            raise

    def delete_entry(self, entry_id: UUID, current_user: User) -> dict:
        """Soft-delete an entry, preserving its versions and report snapshots."""
        try:
            entry = self.version_service.lock_entity_for_update(ENTITY_TYPE, entry_id)
            if entry.is_deleted:
                raise HTTPException(status_code=404, detail="Recommendation entry not found.")

            self.version_service.ensure_baseline_for_existing(ENTITY_TYPE, entry)
            previous = self.version_service.create_snapshot(ENTITY_TYPE, entry)
            now = utc_now()

            entry.is_deleted = True
            entry.deleted_at = now
            entry.is_active = False
            entry.is_default = False
            entry.updated_by = current_user.id
            entry.updated_at = now
            self.db.flush()

            self.version_service.record_updated_version(
                ENTITY_TYPE,
                entry,
                previous,
                current_user=current_user,
                operation="DELETE",
            )
            self.db.commit()
            self.db.refresh(entry)
            return {
                "id": entry.id,
                "message": "Recommendation deleted successfully.",
                "is_deleted": True,
                "deleted_at": entry.deleted_at,
            }
        except HTTPException:
            self.db.rollback()
            raise
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(
                status_code=409,
                detail="Recommendation could not be deleted because it is referenced by another record.",
            ) from exc
        except Exception:
            self.db.rollback()
            raise

    def matching_entries(
        self,
        *,
        application_type_id: UUID,
        defect_class_id: UUID,
        severity: str,
        customer_id: UUID | None,
    ) -> list[RecommendationLibraryEntry]:
        conditions = [
            RecommendationLibraryEntry.application_type_id == application_type_id,
            RecommendationLibraryEntry.defect_class_id == defect_class_id,
            func.lower(RecommendationLibraryEntry.severity) == severity.strip().lower(),
            RecommendationLibraryEntry.is_active.is_(True),
            RecommendationLibraryEntry.is_deleted.is_(False),
        ]
        if customer_id is None:
            conditions.append(RecommendationLibraryEntry.customer_id.is_(None))
            return list(self.db.scalars(
                select(RecommendationLibraryEntry)
                .where(*conditions)
                .order_by(RecommendationLibraryEntry.is_default.desc(), RecommendationLibraryEntry.title)
            ).all())

        customer_rows = list(self.db.scalars(
            select(RecommendationLibraryEntry)
            .where(*conditions, RecommendationLibraryEntry.customer_id == customer_id)
            .order_by(RecommendationLibraryEntry.is_default.desc(), RecommendationLibraryEntry.title)
        ).all())
        if customer_rows:
            return customer_rows
        return list(self.db.scalars(
            select(RecommendationLibraryEntry)
            .where(*conditions, RecommendationLibraryEntry.customer_id.is_(None))
            .order_by(RecommendationLibraryEntry.is_default.desc(), RecommendationLibraryEntry.title)
        ).all())

    def list_options(
        self,
        *,
        application_type_id: UUID,
        defect_class_id: UUID,
        severity: str,
        customer_id: UUID | None,
    ) -> list[dict]:
        app, _mapping, defect, severity_value, _customer = self._validate_dimensions(
            application_type_id=application_type_id,
            defect_class_id=defect_class_id,
            severity=severity,
            customer_id=customer_id,
        )
        rows = self.matching_entries(
            application_type_id=app.id,
            defect_class_id=defect.id,
            severity=severity_value,
            customer_id=customer_id,
        )
        return [
            {
                "id": row.id,
                "title": row.title,
                "recommendation_text": row.recommendation_text,
                "placeholders": extract_placeholders(row.recommendation_text),
                "is_default": row.is_default,
                "version": row.version,
                "customer_id": row.customer_id,
            }
            for row in rows
        ]

    def resolve_options_for_finding(
        self,
        *,
        application_type: str,
        defect_class_id: UUID | None,
        severity: str | None,
        customer_id: UUID | None,
        values: dict,
    ) -> list[dict]:
        if defect_class_id is None or not severity:
            return []
        try:
            app, mapping, defect, severity_value, _customer = self._validate_dimensions(
                application_type=application_type,
                defect_class_id=defect_class_id,
                severity=severity,
                customer_id=customer_id,
            )
            rows = self.matching_entries(
                application_type_id=app.id,
                defect_class_id=defect.id,
                severity=severity_value,
                customer_id=customer_id,
            )
        except HTTPException:
            return []

        results = []
        for entry in rows:
            try:
                resolved, missing = resolve_template(entry.recommendation_text, values)
            except (TypeError, ValueError):
                # Stored/tampered invalid templates must never be considered ready.
                resolved = entry.recommendation_text
                missing = ["__invalid_recommendation_template__"]
            results.append({
                "id": entry.id,
                "title": entry.title,
                "recommendation_text": entry.recommendation_text,
                "resolved_text": resolved,
                "placeholders": extract_placeholders(entry.recommendation_text),
                "missing_placeholders": missing,
                "is_ready": not missing,
                "is_default": entry.is_default,
                "version": entry.version,
                "application_type_id": app.id,
                "defect_class_id": defect.id,
                "failure_mode_label": mapping.display_label_override or defect.display_label,
                "severity": severity_value,
            })
        return results

    def validate_and_snapshot_selection(
        self,
        *,
        recommendation_id: UUID,
        application_type: str,
        defect_class_id: UUID,
        severity: str,
        customer_id: UUID | None,
        values: dict,
        current_user: User | None = None,
        expected_version: int | None = None,
    ) -> dict:
        entry = self.db.get(RecommendationLibraryEntry, recommendation_id)
        if entry is None or entry.is_deleted or not entry.is_active:
            raise HTTPException(status_code=409, detail="The selected recommendation is no longer available. Refresh the list.")
        if expected_version is not None and entry.version != expected_version:
            raise HTTPException(status_code=409, detail="The recommendation version changed. Refresh and select the current version.")

        app, mapping, defect, severity_value, _customer = self._validate_dimensions(
            application_type=application_type,
            defect_class_id=defect_class_id,
            severity=severity,
            customer_id=customer_id,
        )
        if (
            entry.application_type_id != app.id
            or entry.defect_class_id != defect.id
            or entry.severity.strip().lower() != severity_value.strip().lower()
        ):
            raise HTTPException(status_code=422, detail="Selected recommendation does not match this application's failure mode and severity.")

        effective_rows = self.matching_entries(
            application_type_id=app.id,
            defect_class_id=defect.id,
            severity=severity_value,
            customer_id=customer_id,
        )
        if entry.id not in {row.id for row in effective_rows}:
            raise HTTPException(status_code=409, detail="Selected recommendation is outside the effective customer/global scope.")

        try:
            resolved, missing = resolve_template(entry.recommendation_text, values)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422,
                detail="The selected recommendation template is invalid and cannot be used.",
            ) from exc
        if missing:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "Recommendation has unresolved required placeholders.",
                    "missing_placeholders": missing,
                },
            )
        return {
            "recommendation_id": str(entry.id),
            "recommendation_version": entry.version,
            "application_type_id": str(app.id),
            "application_type": app.value,
            "defect_class_id": str(defect.id),
            "failure_mode": defect.ai_key,
            "failure_mode_label": mapping.display_label_override or defect.display_label,
            "severity": severity_value,
            "customer_id": str(entry.customer_id) if entry.customer_id else None,
            "title": entry.title,
            "template_text": entry.recommendation_text,
            "resolved_text": resolved,
            "selected_at": utc_now().isoformat(),
            "selected_by": str(current_user.id) if current_user else None,
        }

    @staticmethod
    def get_placeholder_catalog() -> list[dict[str, str]]:
        return placeholder_catalog()
