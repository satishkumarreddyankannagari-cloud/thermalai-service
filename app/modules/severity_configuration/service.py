from app.common.utils import utc_now
import logging
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.clients.models import Client
from app.modules.configuration.models import DropdownOption
from app.modules.severity_configuration.models import (
    SeverityBand,
    SeverityConfiguration,
)
from app.modules.severity_configuration.repository import (
    SeverityConfigurationRepository,
)
from app.modules.severity_configuration.schemas import (
    SeverityBandCreate,
    SeverityConfigurationCreate,
    SeverityConfigurationListItem,
    SeverityConfigurationResponse,
    SeverityConfigurationSummaryResponse,
    SeverityConfigurationUpdate,
    validate_severity_bands,
)


import json

from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import (
    calculate_changes,
    model_to_audit_dict,
)
from app.modules.users.models import User


logger = logging.getLogger(__name__)


class SeverityConfigurationService:
    def __init__(self, db: Session):
        self.db = db
        self.audit_service = ApplicationLogService(db)

    # ---------------------------------------------------------
    # VALIDATION
    # ---------------------------------------------------------

    def _validate_dropdown_value(
        self,
        dropdown_key: str,
        value: str,
        field_label: str,
    ) -> None:
        option = self.db.scalar(
            select(DropdownOption).where(
                DropdownOption.dropdown_key == dropdown_key,
                func.lower(DropdownOption.value)
                == value.strip().lower(),
                DropdownOption.is_active.is_(True),
            )
        )

        if option is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{field_label} does not exist or is inactive."
                ),
            )

    def _validate_classification_scheme(
        self,
        value: str,
    ) -> None:
        self._validate_dropdown_value(
            "classification_scheme",
            value,
            "Classification scheme",
        )

    def _validate_equipment_category(
        self,
        value: str,
    ) -> None:
        self._validate_dropdown_value(
            "equipment_category",
            value,
            "Equipment category",
        )

    def _validate_severity(
        self,
        value: str,
    ) -> None:
        self._validate_dropdown_value(
            "severity",
            value,
            f"Severity '{value}'",
        )

    def _validate_measurement_options(
        self,
        measurement_type: str,
        comparison_method: str,
        unit: str,
    ) -> tuple[str, str, str]:
        measurement_type = measurement_type.strip().upper()
        comparison_method = comparison_method.strip().upper()
        unit = unit.strip()

        if not measurement_type:
            raise HTTPException(
                status_code=422,
                detail="Measurement type cannot be blank.",
            )

        if not comparison_method:
            raise HTTPException(
                status_code=422,
                detail="Comparison method cannot be blank.",
            )

        if not unit:
            raise HTTPException(
                status_code=422,
                detail="Unit cannot be blank.",
            )

        self._validate_dropdown_value(
            "measurement_type",
            measurement_type,
            "Measurement type",
        )

        self._validate_dropdown_value(
            f"comparison_method:{measurement_type}",
            comparison_method,
            "Comparison method",
        )

        return (
            measurement_type,
            comparison_method,
            unit,
        )

    def _validate_client(
        self,
        client_id: UUID | None,
    ) -> None:
        if client_id is None:
            return

        client = self.db.scalar(
            select(Client).where(
                Client.id == client_id
            )
        )

        if client is None:
            raise HTTPException(
                status_code=422,
                detail="Client does not exist.",
            )

    def _validate_unique_name(
        self,
        name: str,
        classification_scheme: str,
        equipment_category: str,
        client_id: UUID | None,
        exclude_id: UUID | None = None,
    ) -> None:
        statement = select(
            SeverityConfiguration
        ).where(
            SeverityConfiguration.is_deleted.is_(False),
            func.lower(SeverityConfiguration.name)
            == name.strip().lower(),
            SeverityConfiguration.classification_scheme
            == classification_scheme,
            SeverityConfiguration.equipment_category
            == equipment_category,
        )

        if client_id is None:
            statement = statement.where(
                SeverityConfiguration.client_id.is_(None)
            )
        else:
            statement = statement.where(
                SeverityConfiguration.client_id == client_id
            )

        if exclude_id is not None:
            statement = statement.where(
                SeverityConfiguration.id != exclude_id
            )

        if self.db.scalar(statement) is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "A configuration with this name, classification "
                    "scheme, equipment category, and client already exists."
                ),
            )

    # ---------------------------------------------------------
    # SEVERITY BANDS
    # ---------------------------------------------------------

    def _replace_bands(
        self,
        configuration: SeverityConfiguration,
        bands: list[SeverityBandCreate],
    ) -> None:
        validate_severity_bands(bands)

        for band in bands:
            self._validate_severity(band.severity)

        new_bands = [
            SeverityBand(
                priority=band.priority,
                severity=band.severity.strip().upper(),
                min_value=band.min_value,
                max_value=band.max_value,
                action=band.action.strip(),
            )
            for band in bands
        ]

        if inspect(configuration).persistent:
            configuration.severity_bands.clear()
            self.db.flush()

        configuration.severity_bands.extend(new_bands)

    # ---------------------------------------------------------
    # CREATE
    # ---------------------------------------------------------

    def create(
        self,
        data: SeverityConfigurationCreate,
        current_user: User | None = None,
    ) -> SeverityConfigurationResponse:
        scheme = data.classification_scheme.strip()
        category = data.equipment_category.strip()
        name = data.name.strip()

        (
            measurement_type,
            comparison_method,
            unit,
        ) = self._validate_measurement_options(
            data.measurement_type,
            data.comparison_method,
            data.unit,
        )

        self._validate_classification_scheme(scheme)
        self._validate_equipment_category(category)
        self._validate_client(data.client_id)

        self._validate_unique_name(
            name=name,
            classification_scheme=scheme,
            equipment_category=category,
            client_id=data.client_id,
        )

        now = utc_now()

        configuration = SeverityConfiguration(
            name=name,
            classification_scheme=scheme,
            edition=(
                data.edition.strip()
                if data.edition
                else None
            ),
            equipment_category=category,
            measurement_type=measurement_type,
            comparison_method=comparison_method,
            unit=unit,
            client_id=data.client_id,
            status="INACTIVE",
            is_deleted=False,
            created_at=now,
            updated_at=now,
        )

        self._replace_bands(
            configuration,
            data.severity_bands,
        )
        try:
            saved = SeverityConfigurationRepository.create(
                self.db,
                configuration,
            )

            latest_value = json.dumps(
                self._severity_to_audit_dict(saved),
                default=str,
            )

            self._save_severity_audit_log(
                message=(
                    f"Severity configuration {saved.name} "
                    "created successfully"
                ),
                current_user=current_user,
                operation=OperationType.CREATE,
                configuration=saved,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

        except IntegrityError as exc:
            self.db.rollback()

            logger.exception(
                "Database error while creating severity configuration."
            )

            raise HTTPException(
                status_code=409,
                detail=(
                    "Could not create configuration because a database "
                    "constraint was violated. Check the backend logs."
                ),
            ) from exc

        except Exception:
            self.db.rollback()
            raise

        return SeverityConfigurationResponse.model_validate(
            saved,
            from_attributes=True,
        )

    # ---------------------------------------------------------
    # LIST AND FILTER
    # ---------------------------------------------------------

    def list_all(
        self,
        *,
        search: str | None = None,
        classification_scheme: str | None = None,
        equipment_category: str | None = None,
        status_filter: str | None = None,
        client_id: UUID | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[SeverityConfigurationListItem], int]:
        if status_filter is not None and status_filter not in {
            "ACTIVE",
            "INACTIVE",
        }:
            raise HTTPException(
                status_code=422,
                detail="Status must be ACTIVE or INACTIVE.",
            )

        records, total = SeverityConfigurationRepository.list_page(
            self.db,
            search=search,
            classification_scheme=classification_scheme,
            equipment_category=equipment_category,
            status=status_filter,
            client_id=client_id,
            page=page,
            page_size=page_size,
        )

        items = [
            SeverityConfigurationListItem(
                id=record.id,
                name=record.name,
                classification_scheme=record.classification_scheme,
                equipment_category=record.equipment_category,
                measurement_type=record.measurement_type,
                status=record.status,
                severity_band_count=len(record.severity_bands),
            )
            for record in records
        ]

        return items, total

    # ---------------------------------------------------------
    # SUMMARY
    # ---------------------------------------------------------

    def get_summary(
        self,
        client_id: UUID | None = None,
    ) -> SeverityConfigurationSummaryResponse:
        result = SeverityConfigurationRepository.summary(
            self.db,
            client_id=client_id,
        )

        return SeverityConfigurationSummaryResponse(
            **result
        )

    # ---------------------------------------------------------
    # GET ONE
    # ---------------------------------------------------------

    def get_one(
        self,
        configuration_id: UUID,
    ) -> SeverityConfigurationResponse:
        record = SeverityConfigurationRepository.get_by_id(
            self.db,
            configuration_id,
        )

        if record is None:
            raise HTTPException(
                status_code=404,
                detail="Severity configuration not found.",
            )

        return SeverityConfigurationResponse.model_validate(
            record,
            from_attributes=True,
        )

    # ---------------------------------------------------------
    # UPDATE
    # ---------------------------------------------------------

    def update(
        self,
        configuration_id: UUID,
        data: SeverityConfigurationUpdate,
        current_user: User | None = None,
    ) -> SeverityConfigurationResponse:
        record = SeverityConfigurationRepository.get_by_id(
            self.db,
            configuration_id,
        )

        if record is None:
            raise HTTPException(
                status_code=404,
                detail="Severity configuration not found.",
            )

        if record.status != "INACTIVE":
            raise HTTPException(
                status_code=409,
                detail="Only inactive configurations can be updated.",
            )
        
        previous_value = json.dumps(
        self._severity_to_audit_dict(record),
        default=str,
        )

        changes = data.model_dump(
            exclude_unset=True,
            exclude={"severity_bands"},
        )

        bands = data.severity_bands

        required_fields = (
            "name",
            "classification_scheme",
            "equipment_category",
            "measurement_type",
            "comparison_method",
            "unit",
        )

        for field_name in required_fields:
            if (
                field_name in changes
                and changes[field_name] is None
            ):
                raise HTTPException(
                    status_code=422,
                    detail=f"{field_name} cannot be null.",
                )

        if "name" in changes:
            changes["name"] = changes["name"].strip()

        if "classification_scheme" in changes:
            changes["classification_scheme"] = (
                changes["classification_scheme"].strip()
            )

        if "equipment_category" in changes:
            changes["equipment_category"] = (
                changes["equipment_category"].strip()
            )

        if (
            "edition" in changes
            and changes["edition"] is not None
        ):
            changes["edition"] = (
                changes["edition"].strip() or None
            )

        effective_scheme = changes.get(
            "classification_scheme",
            record.classification_scheme,
        )

        effective_category = changes.get(
            "equipment_category",
            record.equipment_category,
        )

        effective_client = changes.get(
            "client_id",
            record.client_id,
        )

        effective_name = changes.get(
            "name",
            record.name,
        )

        effective_measurement_type = changes.get(
            "measurement_type",
            record.measurement_type,
        )

        effective_comparison_method = changes.get(
            "comparison_method",
            record.comparison_method,
        )

        effective_unit = changes.get(
            "unit",
            record.unit,
        )

        (
            effective_measurement_type,
            effective_comparison_method,
            effective_unit,
        ) = self._validate_measurement_options(
            effective_measurement_type,
            effective_comparison_method,
            effective_unit,
        )

        changes["measurement_type"] = (
            effective_measurement_type
        )
        changes["comparison_method"] = (
            effective_comparison_method
        )
        changes["unit"] = effective_unit

        self._validate_classification_scheme(
            effective_scheme
        )

        self._validate_equipment_category(
            effective_category
        )

        self._validate_client(effective_client)

        self._validate_unique_name(
            name=effective_name,
            classification_scheme=effective_scheme,
            equipment_category=effective_category,
            client_id=effective_client,
            exclude_id=configuration_id,
        )

        for field_name, value in changes.items():
            setattr(record, field_name, value)

        if bands is not None:
            self._replace_bands(
                record,
                bands,
            )

        record.updated_at = utc_now()

        try:
            saved = SeverityConfigurationRepository.update(
                self.db,
                record,
            )
        except IntegrityError as exc:
            self.db.rollback()

            logger.exception(
                "Database error while updating severity configuration."
            )

            raise HTTPException(
                status_code=409,
                detail=(
                    "Could not update configuration because a database "
                    "constraint was violated. Check the backend logs."
                ),
            ) from exc
        latest_value = json.dumps(
            self._severity_to_audit_dict(saved),
            default=str,
        )

        audit_changes = calculate_changes(
            previous_value,
            latest_value,
        )

        self._save_severity_audit_log(
            message=(
                f"Severity configuration {saved.name} "
                "updated successfully"
            ),
            current_user=current_user,
            operation=OperationType.UPDATE,
            configuration=saved,
            previous_value=previous_value,
            latest_value=latest_value,
            changes=audit_changes,
        )

        return SeverityConfigurationResponse.model_validate(
            saved,
            from_attributes=True,
        )

    # ---------------------------------------------------------
    # SOFT DELETE
    # ---------------------------------------------------------

    def delete(
        self,
        configuration_id: UUID,
        current_user: User | None = None,
    ) -> None:
        record = SeverityConfigurationRepository.get_by_id(
            self.db,
            configuration_id,
        )

        if record is None:
            raise HTTPException(
                status_code=404,
                detail="Severity configuration not found.",
            )

        if record.status != "INACTIVE":
            raise HTTPException(
                status_code=409,
                detail="Only inactive configurations can be deleted.",
            )
        previous_value = json.dumps(
            self._severity_to_audit_dict(record),
            default=str,
        )

        try:
            SeverityConfigurationRepository.delete(
                self.db,
                record,
            )

            self._save_severity_audit_log(
                message=(
                    f"Severity configuration {configuration_id} "
                    "deleted successfully"
                ),
                current_user=current_user,
                operation=OperationType.DELETE,
                configuration=record,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

        except Exception:
            self.db.rollback()
            raise

    # ---------------------------------------------------------
    # UPDATE STATUS
    # ---------------------------------------------------------

    def update_status(
        self,
        configuration_id: UUID,
        new_status: str,
        current_user: User | None = None,
    ) -> dict[str, object]:
        if new_status not in {"ACTIVE", "INACTIVE"}:
            raise HTTPException(
                status_code=422,
                detail="Status must be ACTIVE or INACTIVE.",
            )

        record = SeverityConfigurationRepository.get_by_id(
            self.db,
            configuration_id,
        )

        if record is None:
            raise HTTPException(
                status_code=404,
                detail="Severity configuration not found.",
            )

        if record.status == new_status:
            return {
                "success": True,
                "message": (
                    f"Configuration is already {new_status}."
                ),
            }

        previous_value = json.dumps(
            self._severity_to_audit_dict(record),
            default=str,
        )

        record.status = new_status
        record.updated_at = utc_now()

        try:
            self.db.commit()
            self.db.refresh(record)
        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to update severity configuration status."
            )

            raise
        latest_value = json.dumps(
            self._severity_to_audit_dict(record),
            default=str,
        )

        audit_changes = calculate_changes(
            previous_value,
            latest_value,
        )

        self._save_severity_audit_log(
            message=(
                f"Severity configuration {record.name} "
                f"status changed from "
                f"{json.loads(previous_value)['status']} "
                f"to {record.status}"
            ),
            current_user=current_user,
            operation=OperationType.UPDATE,
            configuration=record,
            previous_value=previous_value,
            latest_value=latest_value,
            changes=audit_changes,
        )
        return {
            "success": True,
            "message": (
                f"Configuration status changed to {new_status} successfully."
            ),
        }

    @staticmethod
    def _severity_to_audit_dict(
        configuration: SeverityConfiguration,
    ) -> dict:
        result = model_to_audit_dict(configuration)

        result["severity_bands"] = [
            model_to_audit_dict(band)
            for band in configuration.severity_bands
        ]

        return result


    def _save_severity_audit_log(
        self,
        *,
        message: str,
        current_user: User | None,
        operation: OperationType,
        configuration: SeverityConfiguration,
        previous_value: str | None,
        latest_value: str | None,
        changes: dict | None,
    ) -> None:
        self.audit_service.save_log(
            message=message,
            user_name=(
                current_user.email
                if current_user is not None
                else None
            ),
            operation=operation,
            module="SEVERITY_CONFIGURATION",
            entity_type="SEVERITY_CONFIGURATION",
            entity_id=configuration.id,
            previous_value=previous_value,
            latest_value=latest_value,
            changes=changes,
        )

        # The existing repository methods commit the configuration
        # before this audit log is added.
        self.db.commit()


        


        