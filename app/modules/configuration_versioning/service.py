from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.common.utils import utc_now
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.sites.models import Site
from app.modules.configuration.models import (
    DropdownOption,
    ManufacturerModel,
    SiteManufacturer,
    TicketStatus,
    TicketStatusCategory,
)
from app.modules.configuration_versioning.models import ConfigVersionHistory
from app.modules.configuration_versioning.repository import (
    ConfigVersionRepository,
)
from app.modules.recommendation_library.models import RecommendationLibraryEntry, ApplicationDefectClassMapping
from app.modules.clients.models import Client


class ConfigVersionService:
    ENTITY_MODELS = {
        "TICKET_STATUS_CATEGORY": TicketStatusCategory,
        "TICKET_STATUS": TicketStatus,
        "DROPDOWN_OPTION": DropdownOption,
        "SITE_MANUFACTURER": SiteManufacturer,
        "MANUFACTURER_MODEL": ManufacturerModel,
        "RECOMMENDATION_LIBRARY_ENTRY": RecommendationLibraryEntry,
    }

    SNAPSHOT_FIELDS = {
        "TICKET_STATUS_CATEGORY": (
            "id",
            "name",
            "description",
            "sort_order",
        ),
        "TICKET_STATUS": (
            "id",
            "name",
            "category_id",
            "is_initial",
            "is_terminal",
        ),
        "DROPDOWN_OPTION": (
            "id",
            "dropdown_key",
            "value",
            "description",
            "sort_order",
            "ai_service_key",
            "allowed_image_types",
        ),
        "SITE_MANUFACTURER": (
            "id",
            "site_id",
            "name",
        ),
        "MANUFACTURER_MODEL": (
            "id",
            "manufacturer_id",
            "name",
        ),
        "RECOMMENDATION_LIBRARY_ENTRY": (
            "id",
            "application_type_id",
            "defect_class_id",
            "severity",
            "customer_id",
            "title",
            "recommendation_text",
            "is_default",
            "is_active",
            "is_deleted",
        ),
    }

    def __init__(self, db: Session):
        self.db = db
        self.repository = ConfigVersionRepository()

    # ---------------------------------------------------------
    # ENTITY VALIDATION
    # ---------------------------------------------------------

    @classmethod
    def normalize_entity_type(cls, entity_type: str) -> str:
        normalized = entity_type.strip().upper()

        if normalized not in cls.ENTITY_MODELS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported configuration entity type: {entity_type}",
            )

        return normalized

    def lock_entity_for_update(self,entity_type: str,entity_id: UUID,) -> Any:
        """
        Lock an entity before taking its previous snapshot.
        """
        normalized = self.normalize_entity_type(entity_type)
        model = self.ENTITY_MODELS[normalized]

        entity = self.repository.lock_entity(
            self.db,
            model,
            entity_id,
        )

        if entity is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Configuration entity not found",
            )

        return entity

    def _ensure_entity_exists(self,entity_type: str,entity_id: UUID,) -> Any:
        """Find an entity without applying active-only read filters."""
        normalized = self.normalize_entity_type(entity_type)
        entity = self.db.get(self.ENTITY_MODELS[normalized], entity_id)
        if entity is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Configuration entity not found",
            )
        return entity

    # ---------------------------------------------------------
    # SNAPSHOT SERIALIZATION
    # ---------------------------------------------------------

    @staticmethod
    def _json_value(value: Any) -> Any:
        """Convert supported Python values into JSON-compatible values."""
        if isinstance(value, UUID):
            return str(value)

        if isinstance(value, Enum):
            return ConfigVersionService._json_value(value.value)

        if isinstance(value, datetime):
            return value.isoformat()

        if value is None or isinstance(
            value,
            (str, int, float, bool),
        ):
            return value

        if isinstance(value, dict):
            return {
                str(key): ConfigVersionService._json_value(item)
                for key, item in value.items()
            }

        if isinstance(value, (list, tuple)):
            return [
                ConfigVersionService._json_value(item)
                for item in value
            ]

        raise TypeError(
            f"Unsupported value type in configuration snapshot: "
            f"{type(value).__name__}"
        )

    @classmethod
    def create_snapshot(cls,entity_type: str,entity: Any,) -> dict[str, Any]:
        """
        Produce the approved configuration fields for one entity.
        """
        normalized = cls.normalize_entity_type(entity_type)
        fields = cls.SNAPSHOT_FIELDS[normalized]

        snapshot = {
            field: cls._json_value(getattr(entity, field))
            for field in fields
        }

        if snapshot.get("id") is None:
            raise ValueError(
                "Cannot create a configuration snapshot without an entity ID"
            )

        return snapshot

    @staticmethod
    def calculate_changes(
        previous_snapshot: dict[str, Any],
        latest_snapshot: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        changes: dict[str, dict[str, Any]] = {}

        fields = (
            set(previous_snapshot)
            | set(latest_snapshot)
        ) - {"id"}

        for field in sorted(fields):
            old_exists = field in previous_snapshot
            new_exists = field in latest_snapshot

            old_value = previous_snapshot.get(field)
            new_value = latest_snapshot.get(field)

            if old_exists and new_exists and old_value == new_value:
                continue

            changes[field] = {
                "old": old_value,
                "new": new_value,
            }

        return changes

    # ---------------------------------------------------------
    # ACTOR METADATA
    # ---------------------------------------------------------

    @staticmethod
    def _actor_metadata(current_user: Any | None,) -> tuple[UUID | None, str | None]:
        if current_user is None:
            return None, None

        user_id = getattr(current_user, "id", None)

        if user_id is not None and not isinstance(user_id, UUID):
            user_id = UUID(str(user_id))

        user_name = (
            getattr(current_user, "email", None)
            or getattr(current_user, "username", None)
        )

        return user_id, user_name

    # ---------------------------------------------------------
    # CREATE
    # ---------------------------------------------------------

    def record_initial_version(
        self,
        entity_type: str,
        entity: Any,
        current_user: Any | None = None,
    ) -> ConfigVersionHistory:
        normalized = self.normalize_entity_type(entity_type)

        self.db.flush()

        entity_id = entity.id

        existing_max = self.repository.get_latest_version_number(
            self.db,
            normalized,
            entity_id,
        )

        if existing_max is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Configuration version history already exists",
            )

        entity.version = 1
        self.db.flush()

        snapshot = self.create_snapshot(normalized, entity)
        user_id, user_name = self._actor_metadata(current_user)

        history = ConfigVersionHistory(
            entity_type=normalized,
            entity_id=entity_id,
            version_number=1,
            is_current_version=True,
            operation="CREATE",
            snapshot=snapshot,
            changes=None,
            changed_by_user_id=user_id,
            changed_by_user_name=user_name,
            changed_at=utc_now(),
        )

        return self.repository.add_history(self.db, history)

    # ---------------------------------------------------------
    # UPDATE
    # ---------------------------------------------------------

    def record_updated_version(
        self,
        entity_type: str,
        entity: Any,
        previous_snapshot: dict[str, Any],
        current_user: Any | None = None,
        operation: str = "UPDATE",
    ) -> ConfigVersionHistory | None:
        """
        Record an update only when configuration content changed.
        """
        normalized = self.normalize_entity_type(entity_type)
        entity_id = entity.id

        latest_snapshot = self.create_snapshot(normalized, entity)

        changes = self.calculate_changes(
            previous_snapshot,
            latest_snapshot,
        )

        if not changes:
            return None

        max_version = self.repository.get_latest_version_number(
            self.db,
            normalized,
            entity_id,
        )

        if max_version is None:
            baseline_version = max(
                int(getattr(entity, "version", 1) or 1),
                1,
            )

            baseline = ConfigVersionHistory(
                entity_type=normalized,
                entity_id=entity_id,
                version_number=baseline_version,
                is_current_version=True,
                operation="BASELINE",
                snapshot=previous_snapshot,
                changes=None,
                changed_by_user_id=None,
                changed_by_user_name=None,
                changed_at=utc_now(),
            )

            self.repository.add_history(self.db, baseline)
            max_version = baseline_version

        next_version = max_version + 1

        # The entity row must already be locked by the caller.
        # All operations remain in the same transaction.
        self.repository.clear_current_versions(
            self.db,
            normalized,
            entity_id,
        )

        entity.version = next_version
        self.db.flush()

        user_id, user_name = self._actor_metadata(current_user)

        history = ConfigVersionHistory(
            entity_type=normalized,
            entity_id=entity_id,
            version_number=next_version,
            is_current_version=True,
            operation=operation,
            snapshot=latest_snapshot,
            changes=changes,
            changed_by_user_id=user_id,
            changed_by_user_name=user_name,
            changed_at=utc_now(),
        )

        return self.repository.add_history(self.db, history)

    # ---------------------------------------------------------
    # HISTORY LIST
    # ---------------------------------------------------------

    def get_history(self,entity_type: str,entity_id: UUID,) -> list[dict[str, Any]]:
        normalized = self.normalize_entity_type(entity_type)
        self._ensure_entity_exists(normalized, entity_id)

        records = self.repository.get_history(
            self.db,
            normalized,
            entity_id,
        )

        if not records:
            try:
                # Lock the entity before attempting baseline recovery.
                entity = self.lock_entity_for_update(
                    normalized,
                    entity_id,
                )
                # Recheck after acquiring the lock to avoid unnecessarily
                # creating a baseline if another transaction just created history.
                records = self.repository.get_history(
                    self.db,
                    normalized,
                    entity_id,
                )
                if not records:
                    self.ensure_baseline_for_existing(
                        normalized,
                        entity,
                    )
                    # A recovery baseline must be persisted because this
                    # endpoint is expected to return it on subsequent requests.
                    self.db.commit()

                    records = self.repository.get_history(
                        self.db,
                        normalized,
                        entity_id,
                    )

            except Exception:
                self.db.rollback()
                raise

        if not records:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Configuration version history not found",
            )

        return [
            {
                "version_number": record.version_number,
                "operation": record.operation,
                "changed_at": record.changed_at,
                "changed_by_user_name": record.changed_by_user_name,
                "changed_fields": sorted(
                    (record.changes or {}).keys()
                ),
                "is_current_version": record.is_current_version,
            }
            for record in records
        ]

    # ---------------------------------------------------------
    # DIFF COMPARISON
    # ---------------------------------------------------------

    def compare_versions(
        self,
        entity_type: str,
        entity_id: UUID,
        from_version: int,
        to_version: int,
    ) -> dict[str, Any]:
        """Compare two existing revisions, including nonadjacent versions."""
        normalized = self.normalize_entity_type(entity_type)

        if from_version < 1 or to_version < 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Version numbers must be positive integers",
            )

        if from_version == to_version:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Select two different versions to compare",
            )
        self._ensure_entity_exists(normalized, entity_id)

        source = self.repository.get_version(
            self.db,
            normalized,
            entity_id,
            from_version,
        )

        target = self.repository.get_version(
            self.db,
            normalized,
            entity_id,
            to_version,
        )

        if source is None or target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="One or both requested versions were not found",
            )

        old_snapshot = source.snapshot
        new_snapshot = target.snapshot

        diff: list[dict[str, Any]] = []

        fields = (
            set(old_snapshot)
            | set(new_snapshot)
        ) - {"id"}

        for field in sorted(fields):
            old_exists = field in old_snapshot
            new_exists = field in new_snapshot

            old_value = old_snapshot.get(field)
            new_value = new_snapshot.get(field)

            if not old_exists:
                field_status = "ADDED"
            elif not new_exists:
                field_status = "REMOVED"
            elif old_value != new_value:
                field_status = "MODIFIED"
            else:
                field_status = "UNCHANGED"

            diff.append(
                {
                    "field": field,
                    "old_value": old_value,
                    "new_value": new_value,
                    "status": field_status,
                }
            )

        def metadata(
            record: ConfigVersionHistory,
        ) -> dict[str, Any]:
            return {
                "version_number": record.version_number,
                "operation": record.operation,
                "changed_at": record.changed_at,
                "changed_by_user_id": (
                    str(record.changed_by_user_id)
                    if record.changed_by_user_id
                    else None
                ),
                "changed_by_user_name": record.changed_by_user_name,
                "is_current_version": record.is_current_version,
            }

        return {
            "from_version": from_version,
            "to_version": to_version,
            "diff": diff,
        }

    # ---------------------------------------------------------
    # RESTORE
    # ---------------------------------------------------------

    UUID_FIELDS = {
        "TICKET_STATUS": ("category_id",),
        "SITE_MANUFACTURER": ("site_id",),
        "MANUFACTURER_MODEL": ("manufacturer_id",),
        "RECOMMENDATION_LIBRARY_ENTRY": (
            "application_type_id", "defect_class_id", "customer_id"
        ),
    }

    def _validated_restore_snapshot(
        self,
        entity_type: str,
        entity: Any,
        snapshot: Any,
    ) -> dict[str, Any]:
        """Validate a stored snapshot and convert UUID strings to UUIDs."""
        normalized = self.normalize_entity_type(entity_type)
        expected_fields = set(self.SNAPSHOT_FIELDS[normalized])
        # Historical versions created before the soft-delete migration do not
        # contain this field; for those snapshots, the legacy value is False.
        required_fields = expected_fields - (
            {"is_deleted"} if normalized == "RECOMMENDATION_LIBRARY_ENTRY" else set()
        )

        if (
            not isinstance(snapshot, dict)
            or not required_fields.issubset(snapshot.keys())
            or str(snapshot.get("id")) != str(entity.id)
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The selected configuration snapshot is inconsistent",
            )

        prepared = {
            field: (snapshot.get(field, False) if normalized == "RECOMMENDATION_LIBRARY_ENTRY" and field == "is_deleted" else snapshot[field])
            for field in self.SNAPSHOT_FIELDS[normalized]
        }

        nullable_uuid_fields = {
            "RECOMMENDATION_LIBRARY_ENTRY": {"customer_id"},
        }
        for field in self.UUID_FIELDS.get(normalized, ()):
            if prepared[field] is None and field in nullable_uuid_fields.get(normalized, set()):
                continue
            try:
                prepared[field] = UUID(str(prepared[field]))
            except (TypeError, ValueError, AttributeError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"The selected configuration snapshot has an invalid "
                        f"{field} value"
                    ),
                ) from exc

        string_fields = {
            "TICKET_STATUS_CATEGORY": ("name", "description"),
            "TICKET_STATUS": ("name",),
            "DROPDOWN_OPTION": ("dropdown_key", "value", "description"),
            "SITE_MANUFACTURER": ("name",),
            "MANUFACTURER_MODEL": ("name",),
            "RECOMMENDATION_LIBRARY_ENTRY": (
                "severity", "title", "recommendation_text"
            ),
        }[normalized]
        for field in string_fields:
            if not isinstance(prepared[field], str):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"The selected configuration snapshot has an invalid "
                        f"{field} value"
                    ),
                )

        integer_fields = {
            "TICKET_STATUS_CATEGORY": ("sort_order",),
            "DROPDOWN_OPTION": ("sort_order",),
        }.get(normalized, ())
        for field in integer_fields:
            if type(prepared[field]) is not int:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"The selected configuration snapshot has an invalid "
                        f"{field} value"
                    ),
                )

        if normalized == "RECOMMENDATION_LIBRARY_ENTRY" and (
            type(prepared["is_default"]) is not bool
            or type(prepared["is_active"]) is not bool
            or type(prepared["is_deleted"]) is not bool
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The selected recommendation snapshot has invalid status flags",
            )

        if normalized == "TICKET_STATUS" and (
            type(prepared["is_initial"]) is not bool
            or type(prepared["is_terminal"]) is not bool
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The selected ticket status snapshot is inconsistent",
            )

        return prepared

    def _validate_restore_constraints(
        self,
        entity_type: str,
        entity: Any,
        snapshot: dict[str, Any],
    ) -> None:
        """Apply the uniqueness and relationship checks used by configuration CRUD."""
        normalized = self.normalize_entity_type(entity_type)
        entity_id = entity.id

        if normalized == "TICKET_STATUS_CATEGORY":
            duplicate = self.db.scalar(
                select(TicketStatusCategory).where(
                    TicketStatusCategory.name == snapshot["name"],
                    TicketStatusCategory.id != entity_id,
                )
            )
            if duplicate is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A category with the restored name already exists",
                )

        elif normalized == "TICKET_STATUS":
            duplicate = self.db.scalar(
                select(TicketStatus).where(
                    TicketStatus.name == snapshot["name"],
                    TicketStatus.id != entity_id,
                )
            )
            if duplicate is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A ticket status with the restored name already exists",
                )

            category = self.db.get(TicketStatusCategory, snapshot["category_id"])
            if category is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The saved ticket status category no longer exists",
                )

            if entity.is_active and not category.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "Cannot restore an active ticket status "
                        "with an inactive category"
                    ),
                )

            if entity.is_active and snapshot["is_initial"]:
                existing_initial = self.db.scalar(
                    select(TicketStatus).where(
                        TicketStatus.is_active.is_(True),
                        TicketStatus.is_initial.is_(True),
                        TicketStatus.id != entity_id,
                    )
                )
                if existing_initial is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="An initial ticket status already exists",
                    )

        elif normalized == "DROPDOWN_OPTION":
            if snapshot["dropdown_key"] != entity.dropdown_key:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A dropdown option's dropdown key cannot be changed by restore",
                )

            duplicate_value = self.db.scalar(
                select(DropdownOption).where(
                    DropdownOption.dropdown_key == snapshot["dropdown_key"],
                    DropdownOption.value == snapshot["value"],
                    DropdownOption.id != entity_id,
                )
            )
            if duplicate_value is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A dropdown option with the restored value already exists",
                )

            if entity.is_active:
                occupied_sort_order = self.db.scalar(
                    select(DropdownOption).where(
                        DropdownOption.dropdown_key == snapshot["dropdown_key"],
                        DropdownOption.sort_order == snapshot["sort_order"],
                        DropdownOption.is_active.is_(True),
                        DropdownOption.id != entity_id,
                    )
                )
                if occupied_sort_order is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Dropdown sort order already exists",
                    )

        elif normalized == "SITE_MANUFACTURER":
            if snapshot["site_id"] != entity.site_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A manufacturer cannot be moved to another site by restore",
                )

            if self.db.get(Site, snapshot["site_id"]) is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The saved manufacturer site no longer exists",
                )

            duplicate = self.db.scalar(
                select(SiteManufacturer).where(
                    SiteManufacturer.site_id == snapshot["site_id"],
                    SiteManufacturer.name == snapshot["name"],
                    SiteManufacturer.id != entity_id,
                )
            )
            if duplicate is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A manufacturer with the restored name already exists for this site",
                )

        elif normalized == "MANUFACTURER_MODEL":
            if snapshot["manufacturer_id"] != entity.manufacturer_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A model cannot be moved to another manufacturer by restore",
                )

            manufacturer = self.db.get(SiteManufacturer, snapshot["manufacturer_id"])
            if manufacturer is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The saved manufacturer no longer exists",
                )
            if entity.is_active and not manufacturer.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Cannot restore an active model for an inactive manufacturer",
                )

            duplicate = self.db.scalar(
                select(ManufacturerModel).where(
                    ManufacturerModel.manufacturer_id == snapshot["manufacturer_id"],
                    ManufacturerModel.name == snapshot["name"],
                    ManufacturerModel.id != entity_id,
                )
            )
            if duplicate is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A model with the restored name already exists for this manufacturer",
                )

        elif normalized == "RECOMMENDATION_LIBRARY_ENTRY":
            if entity.is_deleted or snapshot["is_deleted"]:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Deleted recommendation entries cannot be restored or reactivated.",
                )

            app = self.db.get(DropdownOption, snapshot["application_type_id"])
            if app is None or app.dropdown_key != "application_type" or not app.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The saved application type is no longer active",
                )

            mapping = self.db.scalar(
                select(ApplicationDefectClassMapping).where(
                    ApplicationDefectClassMapping.application_type_id == snapshot["application_type_id"],
                    ApplicationDefectClassMapping.defect_class_id == snapshot["defect_class_id"],
                    ApplicationDefectClassMapping.is_active.is_(True),
                    ApplicationDefectClassMapping.is_recommendable.is_(True),
                )
            )
            if mapping is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The saved failure mode is no longer mapped as recommendable for this application",
                )

            severity_option = self.db.scalar(
                select(DropdownOption).where(
                    DropdownOption.dropdown_key == "severity",
                    func.lower(DropdownOption.value) == snapshot["severity"].strip().lower(),
                    DropdownOption.is_active.is_(True),
                )
            )
            if severity_option is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The saved severity is no longer active",
                )

            if snapshot["customer_id"] is not None:
                customer = self.db.get(Client, snapshot["customer_id"])
                if customer is None or customer.is_deleted or str(customer.status or "").lower() != "active":
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="The saved customer is no longer active",
                    )

            if snapshot["is_active"] and snapshot["is_default"]:
                conditions = [
                    RecommendationLibraryEntry.application_type_id == snapshot["application_type_id"],
                    RecommendationLibraryEntry.defect_class_id == snapshot["defect_class_id"],
                    func.lower(RecommendationLibraryEntry.severity) == snapshot["severity"].strip().lower(),
                    RecommendationLibraryEntry.is_active.is_(True),
                    RecommendationLibraryEntry.is_deleted.is_(False),
                    RecommendationLibraryEntry.is_default.is_(True),
                    RecommendationLibraryEntry.id != entity_id,
                ]
                if snapshot["customer_id"] is None:
                    conditions.append(RecommendationLibraryEntry.customer_id.is_(None))
                else:
                    conditions.append(RecommendationLibraryEntry.customer_id == snapshot["customer_id"])
                duplicate_default = self.db.scalar(
                    select(RecommendationLibraryEntry.id).where(*conditions).limit(1)
                )
                if duplicate_default is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Another active default recommendation already exists for the restored scope",
                    )

    def restore_version(
        self,
        entity_type: str,
        entity_id: UUID,
        version_number: int,
        current_user: Any | None = None,
    ) -> dict[str, Any]:
        normalized = self.normalize_entity_type(entity_type)

        if version_number < 1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Version number must be a positive integer",
            )

        entity = self.lock_entity_for_update(normalized, entity_id)
        target = self.repository.get_version(
            self.db,
            normalized,
            entity_id,
            version_number,
            for_update=True,
        )

        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Configuration version not found",
            )

        if target.is_current_version and entity.version == target.version_number:
            return {
                "message": f"Configuration is already at version {target.version_number}",
            }

        snapshot = self._validated_restore_snapshot(
            normalized,
            entity,
            target.snapshot,
        )
        self._validate_restore_constraints(normalized, entity, snapshot)

        previous_snapshot = self.create_snapshot(normalized, entity)
        previous_version_number = int(getattr(entity, "version", 1) or 1)
        was_active = bool(getattr(entity, "is_active", True))

        for field in self.SNAPSHOT_FIELDS[normalized]:
            if field != "id":
                setattr(entity, field, snapshot[field])

        entity.version = target.version_number
        if hasattr(entity, "updated_at"):
            entity.updated_at = utc_now()

        self.db.flush()

        self.repository.clear_current_versions(
            self.db,
            normalized,
            entity_id,
        )
        set_committed_value(target, "is_current_version", False)
        target.is_current_version = True
        self.db.flush()

        restored_snapshot = self.create_snapshot(normalized, entity)
        changes = self.calculate_changes(previous_snapshot, restored_snapshot)
        if previous_version_number != target.version_number:
            changes["version"] = {
                "old": previous_version_number,
                "new": target.version_number,
            }

        actor_name = (
            getattr(current_user, "email", None)
            or getattr(current_user, "username", None)
        )
        ApplicationLogService(self.db).save_log(
            message=(
                f"Configuration entity '{normalized}' restored to version "
                f"{target.version_number}"
            ),
            user_name=actor_name,
            operation=OperationType.UPDATE,
            module="CONFIGURATION",
            entity_type=normalized,
            entity_id=entity_id,
            previous_value={
                "version": previous_version_number,
                "is_active": was_active,
                "snapshot": previous_snapshot,
            },
            latest_value={
                "version": target.version_number,
                "is_active": was_active,
                "snapshot": restored_snapshot,
            },
            changes=changes,
        )

        return {
            "message": f"Configuration restored to version {target.version_number}",
        }

    def ensure_baseline_for_existing(self,entity_type: str,entity: Any,) -> ConfigVersionHistory:
        normalized = self.normalize_entity_type(entity_type)
        entity_id = entity.id
        current_version_number = max(
            int(getattr(entity, "version", 1) or 1),
            1,
        )

        latest_version = self.repository.get_latest_version_number(
            self.db,
            normalized,
            entity_id,
        )

        if latest_version is not None:
            history = self.repository.get_version(
                self.db,
                normalized,
                entity_id,
                current_version_number,
                for_update=True,
            )

            if history is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "Configuration version history is inconsistent "
                        "with the current entity version"
                    ),
                )

            if not history.is_current_version:
                self.repository.clear_current_versions(
                    self.db,
                    normalized,
                    entity_id,
                )
                history.is_current_version = True
                self.db.flush()

            return history

        entity.version = current_version_number
        snapshot = self.create_snapshot(normalized, entity)

        baseline = ConfigVersionHistory(
            entity_type=normalized,
            entity_id=entity_id,
            version_number=current_version_number,
            is_current_version=True,
            operation="BASELINE",
            snapshot=snapshot,
            changes=None,
            changed_by_user_id=None,
            changed_by_user_name=None,
            changed_at=utc_now(),
        )

        return self.repository.add_history(self.db, baseline)
