import json
import re
from datetime import datetime
from uuid import UUID
from sqlalchemy import CHAR, MetaData, Table, cast, func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql import quoted_name

from app.common.utils import utc_now, generate_uuid
from app.core.exceptions import AppException
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import model_to_audit_dict
from app.modules.users.models import User
from app.modules.assets_configuration.constants import (
    CANONICAL_STANDARD_FIELDS,
    SUPPORTED_FIELD_TYPES,
    RESERVED_FIELD_KEYS,
)
from app.modules.assets_configuration.dynamic_tables import (
    generate_dynamic_table_name,
    create_dynamic_asset_table,
    add_column_to_dynamic_table,
    sanitize_identifier,
    validate_identifier,
)
from app.modules.assets_configuration.validator import (
    parse_field_options,
    validate_asset_field_value,
)
from app.modules.assets_configuration.models import (
    AssetType,
    AssetTypeStandardField,
    AssetTypeFieldMaster,
)
from app.modules.assets_configuration.repository import AssetConfigurationRepository
from app.modules.assets_configuration.schemas import (
    AssetTypeCreate,
    AssetTypeUpdate,
    AssetTypeResponse,
    AssetTypeFieldCreate,
    AssetTypeFieldUpdate,
    AssetTypeFieldResponse,
    AssetTypeStandardFieldItem,
    ConsolidatedAssetTypeFieldsResponse,
    ConfigurationActionResponse,
    StandardFieldCreate,
    StandardFieldUpdate,
    StandardFieldResponse,
    AssetTypePageResponse,
    AssetTypeFieldPageResponse,
)

# In-memory tracking of explicitly configured mappings to distinguish initial mapping from duplicate POST calls
_explicitly_configured_mappings: set[tuple[UUID, str]] = set()

def generate_asset_type_key(type_name: str) -> str:
    """Generate an uppercase key from the asset type name."""

    key = re.sub(
        r"[^A-Z0-9]+",
        "_",
        type_name.strip().upper(),
    ).strip("_")

    if not key:
        raise AppException(
            "Unable to generate asset type key from the provided name.",
            status_code=400,
        )

    return key[:100].rstrip("_")


def generate_field_key(field_label: str) -> str:
    """Generate a lowercase key from the field label."""

    key = re.sub(
        r"[^a-z0-9]+",
        "_",
        field_label.strip().lower(),
    ).strip("_")

    if not key:
        raise AppException(
            "Unable to generate field key from the provided label.",
            status_code=400,
        )

    return key[:100].rstrip("_")


class AssetConfigurationService:
    """
    Service layer for dynamic asset type, standard field, and field configuration.
    Enforces business rules, canonical mappings, uniqueness, and transactional audit logging.
    """

    def __init__(self, db: Session):
        self.db = db
        self.repository = AssetConfigurationRepository(db)
        self.audit_service = ApplicationLogService(db)

    @staticmethod
    def _coerce_display_order(value: object) -> int | None:
        """Return an integer display order, or None for missing/invalid values."""
        if value is None or isinstance(value, bool):
            return None
        try:
            # Existing JSON schemas may contain either integer or string values.
            text_value = str(value).strip()
            if not text_value:
                return None
            return int(text_value)
        except (TypeError, ValueError):
            return None

    def _next_display_order(self, field_schema: list[dict]) -> int:
        """Return the next unused sequential order after the current maximum."""
        existing_orders = [
            order
            for field in field_schema
            if (order := self._coerce_display_order(field.get("display_order"))) is not None
        ]
        return max(existing_orders, default=0) + 1

    def _validate_unique_display_order(
        self,
        asset_type: AssetType,
        display_order: int,
        exclude_field_identifier: UUID | str | None = None,
    ) -> None:
        """Ensure display_order is unique within this asset type's field schema.

        Inactive fields are included because their display order remains reserved.
        When updating a field, its own ID/key is excluded from the comparison.
        """
        target_order = self._coerce_display_order(display_order)
        if target_order is None:
            raise AppException("Display order must be a valid whole number.", status_code=400)

        excluded_identifier = (
            str(exclude_field_identifier)
            if exclude_field_identifier is not None
            else None
        )

        for existing_field in (asset_type.field_schema or []):
            if excluded_identifier is not None and (
                str(existing_field.get("id")) == excluded_identifier
                or str(existing_field.get("field_key")) == excluded_identifier
            ):
                continue

            existing_order = self._coerce_display_order(
                existing_field.get("display_order")
            )
            if existing_order == target_order:
                existing_label = (
                    existing_field.get("field_label")
                    or existing_field.get("field_key")
                    or "another field"
                )
                raise AppException(
                    f"Display order {target_order} is already used by "
                    f"'{existing_label}' in asset type '{asset_type.type_name}'. "
                    "Please choose a different display order.",
                    status_code=409,
                )

    def _ensure_dynamic_table_exists(self, asset_type: AssetType) -> str:
        """
        Ensures the physical dynamic table exists for this asset type.
        Idempotent: creates the table if missing and updates dynamic_table_name.
        """
        if not asset_type.dynamic_table_name:
            t_name = generate_dynamic_table_name(asset_type.type_name, asset_type.type_key)
            if self.repository.get_asset_type_by_dynamic_table(t_name):
                raise AppException(
                    f"Dynamic table name '{t_name}' already exists.",
                    status_code=409,
                )
            asset_type.dynamic_table_name = t_name
            if asset_type.field_schema is None:
                asset_type.field_schema = []
            self.db.flush()

        create_dynamic_asset_table(self.db, asset_type.dynamic_table_name)
        return asset_type.dynamic_table_name

    def _resolve_equipment_category(
        self, category_str: str | None, category_id: UUID | None
    ) -> tuple[str | None, UUID | None]:
        from app.modules.configuration.models import DropdownOption
        if category_id is not None:
            opt = (
                self.db.query(DropdownOption)
                .filter(
                    DropdownOption.id == category_id,
                    DropdownOption.dropdown_key == "equipment_category",
                )
                .first()
            )
            if not opt:
                raise AppException(
                    f"Equipment category with ID '{category_id}' not found.",
                    status_code=404,
                )
            if category_str and category_str.strip().lower() != opt.value.lower():
                raise AppException(
                    f"equipment_category '{category_str}' does not match option value '{opt.value}'.",
                    status_code=400,
                )
            return opt.value, opt.id

        if category_str and category_str.strip():
            trimmed = category_str.strip()
            opt = (
                self.db.query(DropdownOption)
                .filter(
                    DropdownOption.dropdown_key == "equipment_category",
                    func.lower(DropdownOption.value) == trimmed.lower(),
                )
                .first()
            )
            if not opt:
                raise AppException(
                    f"Equipment category '{trimmed}' not found in configuration.",
                    status_code=400,
                )
            return opt.value, opt.id

        return None, None

    # ==========================================================================
    # ASSET TYPE MANAGEMENT
    # ==========================================================================

    def create_asset_type(
        self, data: AssetTypeCreate, current_user: User, trace_id: str | None = None
    ) -> AssetTypeResponse:
        # Generate Asset Type Key automatically from Asset Type Name.
        base_key = generate_asset_type_key(data.type_name)

        key = base_key
        counter = 2

        # Ensure generated key is unique.
        while self.repository.get_asset_type_by_key(key):
            suffix = f"_{counter}"
            key = f"{base_key[:100 - len(suffix)].rstrip('_')}{suffix}"
            counter += 1

        resolved_category, resolved_category_id = self._resolve_equipment_category(
            data.equipment_category,
            data.equipment_category_id,
        )

        if not resolved_category or not resolved_category_id:
            raise AppException(
                "Both equipment category name and ID are required.",
                status_code=400,
            )

        # Generate unique physical MySQL table name (max 64 chars)
        dyn_table_name = generate_dynamic_table_name(data.type_name, key)

        if self.repository.get_asset_type_by_dynamic_table(dyn_table_name):
            raise AppException(
                f"Dynamic table name '{dyn_table_name}' already exists.",
                status_code=409,
            )

        now = utc_now()
        asset_type = AssetType(
            type_key=key,
            type_name=data.type_name.strip(),
            description=data.description.strip() if data.description else None,
            equipment_category=resolved_category,
            equipment_category_id=resolved_category_id,
            dynamic_table_name=dyn_table_name,
            field_schema=[],
            is_active=data.is_active,
            created_at=now,
            updated_at=now,
        )

        try:
            self.repository.create_asset_type(asset_type)
            self.db.flush()

            # Automatically create the physical dynamic table in MySQL
            create_dynamic_asset_table(self.db, dyn_table_name)

            latest_value = json.dumps(
                model_to_audit_dict(asset_type),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Asset type '{asset_type.type_name}' created successfully",
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="ASSETS_CONFIGURATION",
                entity_type="ASSET_TYPE",
                entity_id=asset_type.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(asset_type)
            return AssetTypeResponse.model_validate(asset_type)

        except IntegrityError as exc:
            self.db.rollback()
            raise AppException(
                f"Asset type with key '{key}' already exists.",
                status_code=409,
            ) from exc
        except Exception:
            self.db.rollback()
            raise

    def get_asset_type_by_id(self, asset_type_id: UUID) -> AssetTypeResponse:
        asset_type = self.repository.get_asset_type_by_id(asset_type_id)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )
        return AssetTypeResponse.model_validate(asset_type)

    def list_asset_types(
        self,
        is_active: bool | None = None,
        equipment_category: str | None = None,
        equipment_category_id: UUID | None = None,
    ) -> list[AssetTypeResponse]:
        items = self.repository.list_asset_types(
            is_active=is_active,
            equipment_category=equipment_category,
            equipment_category_id=equipment_category_id,
        )
        return [AssetTypeResponse.model_validate(item) for item in items]

    
    def list_asset_types_paginated(
        self,
        is_active: bool | None = None,
        equipment_category: str | None = None,
        equipment_category_id: UUID | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> AssetTypePageResponse:
        """
        Retrieve paginated asset types with optional filters.
        """

        items, total = self.repository.list_asset_types_paginated(
            is_active=is_active,
            equipment_category=equipment_category,
            equipment_category_id=equipment_category_id,
            page=page,
            page_size=page_size,
        )

        total_pages = (
            (total + page_size - 1) // page_size
            if total > 0
            else 0
        )

        return AssetTypePageResponse(
            items=[
                AssetTypeResponse.model_validate(item)
                for item in items
            ],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )


    
    def update_asset_type(
        self,
        asset_type_id: UUID,
        data: AssetTypeUpdate,
        current_user: User,
        trace_id: str | None = None,
    ) -> AssetTypeResponse:
        asset_type = self.repository.get_asset_type_by_id(asset_type_id)

        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )

        previous_value = json.dumps(
            model_to_audit_dict(asset_type),
            default=str,
        )

        update_dict = data.model_dump(exclude_unset=True)

        if "type_name" in update_dict and update_dict["type_name"]:
            asset_type.type_name = update_dict["type_name"].strip()

        if "description" in update_dict:
            asset_type.description = (
                update_dict["description"].strip()
                if update_dict["description"]
                else None
            )

        # Update equipment category only when one of its fields is supplied.
        if (
            "equipment_category" in update_dict
            or "equipment_category_id" in update_dict
        ):
            # Reject attempts to clear either mandatory field.
            if (
                "equipment_category" in update_dict
                and not update_dict["equipment_category"]
            ):
                raise AppException(
                    "Equipment category cannot be empty.",
                    status_code=400,
                )

            if (
                "equipment_category_id" in update_dict
                and update_dict["equipment_category_id"] is None
            ):
                raise AppException(
                    "Equipment category ID cannot be empty.",
                    status_code=400,
                )

            # Use the newly supplied value or preserve the existing value.
            cat_str = (
                update_dict["equipment_category"]
                if "equipment_category" in update_dict
                else asset_type.equipment_category
            )

            cat_id = (
                update_dict["equipment_category_id"]
                if "equipment_category_id" in update_dict
                else asset_type.equipment_category_id
            )

            # If only the category name changes, resolve its ID.
            if (
                "equipment_category" in update_dict
                and "equipment_category_id" not in update_dict
            ):
                cat_id = None

            # If only the category ID changes, resolve its name.
            elif (
                "equipment_category_id" in update_dict
                and "equipment_category" not in update_dict
            ):
                cat_str = None

            res_cat, res_cat_id = self._resolve_equipment_category(
                cat_str,
                cat_id,
            )

            if not res_cat or not res_cat_id:
                raise AppException(
                    "Both equipment category name and ID are required.",
                    status_code=400,
                )

            asset_type.equipment_category = res_cat
            asset_type.equipment_category_id = res_cat_id

        if "is_active" in update_dict and update_dict["is_active"] is not None:
            asset_type.is_active = update_dict["is_active"]

        now = utc_now()
        asset_type.updated_at = now

        try:
            self.repository.update_asset_type(asset_type)

            latest_value = json.dumps(
                model_to_audit_dict(asset_type),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Asset type '{asset_type.type_name}' updated successfully",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="ASSETS_CONFIGURATION",
                entity_type="ASSET_TYPE",
                entity_id=asset_type.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(asset_type)

            return AssetTypeResponse.model_validate(asset_type)

        except Exception:
            self.db.rollback()
            raise


    def set_asset_type_status(
        self,
        asset_type_id: UUID,
        is_active: bool,
        current_user: User,
    ) -> AssetTypeResponse:
        asset_type = self.repository.get_asset_type_by_id(asset_type_id)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )

        previous_value = json.dumps(
            model_to_audit_dict(asset_type),
            default=str,
        )

        old_is_active = asset_type.is_active
        now = utc_now()
        asset_type.updated_at = now

        action = "activated" if is_active else "deactivated"

        try:
            self.repository.set_asset_type_status(asset_type, is_active)

            latest_value = json.dumps(
                model_to_audit_dict(asset_type),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Asset type '{asset_type.type_name}' {action} successfully",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="ASSETS_CONFIGURATION",
                entity_type="ASSET_TYPE",
                entity_id=asset_type.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(asset_type)
            return AssetTypeResponse.model_validate(asset_type)
        except Exception:
            self.db.rollback()
            raise

    set_asset_type_active_status = set_asset_type_status

    def delete_asset_type(
        self,
        asset_type_id: UUID,
        current_user: User,
        trace_id: str | None = None,
    ) -> ConfigurationActionResponse:
        asset_type_uuid = UUID(str(asset_type_id)) if not isinstance(asset_type_id, UUID) else asset_type_id
        asset_type = self.repository.get_asset_type_by_id(asset_type_uuid)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )

        # Check whether assets or other records are associated with this asset type
        associated_assets_count = self.repository.count_assets_by_asset_type(
            asset_type_id=asset_type.id,
            type_key=asset_type.type_key,
        )
        if associated_assets_count > 0:
            raise AppException(
                f"Cannot delete asset type '{asset_type.type_name}'. "
                f"There are {associated_assets_count} asset(s) associated with this asset type. "
                f"Please delete or reassign associated assets first, or deactivate the asset type.",
                status_code=409,
            )

        previous_value = json.dumps(
            model_to_audit_dict(asset_type),
            default=str,
        )
        type_name = asset_type.type_name

        try:
            # Clear in-memory tracked mappings for this asset type
            to_remove = [k for k in _explicitly_configured_mappings if k[0] == asset_type.id]
            for k in to_remove:
                _explicitly_configured_mappings.discard(k)

            self.repository.delete_asset_type(asset_type)

            self.audit_service.save_log(
                message=f"Asset type '{type_name}' deleted successfully",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="ASSETS_CONFIGURATION",
                entity_type="ASSET_TYPE",
                entity_id=asset_type.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()
            return ConfigurationActionResponse(
                success=True,
                message=f"Asset type '{type_name}' deleted successfully.",
            )
        except Exception:
            self.db.rollback()
            raise


    # ==========================================================================
    # FIELD MASTER (CONFIGURATION PER ASSET TYPE)
    # ==========================================================================

    def add_field_to_asset_type(
        self,
        asset_type_id: UUID,
        data: AssetTypeFieldCreate,
        current_user: User,
        trace_id: str | None = None,
    ) -> AssetTypeFieldResponse:
        asset_type = self.repository.get_asset_type_by_id(asset_type_id)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )

        if not asset_type.is_active:
            raise AppException(
                f"Cannot configure fields for inactive asset type '{asset_type.type_name}'.",
                status_code=400,
            )

        # Generate Field Key automatically from Field Label.
        field_label = data.field_label.strip()

        base_key = sanitize_identifier(
            generate_field_key(field_label)
        )

        if not base_key:
            raise AppException(
                "Unable to generate field key from the provided label.",
                status_code=400,
            )

        validate_identifier(base_key, "field key")
        # Reject reserved keys before generating a unique suffix.
        if base_key in {
            "manufacturer",
            "model",
            "manufacturer_id",
            "model_id",
        }:
            raise AppException(
                "Manufacturer and Model are common Asset properties "
                "and cannot be configured as type-specific dynamic fields.",
                status_code=400,
            )

        if base_key in RESERVED_FIELD_KEYS:
            raise AppException(
                f"Field key '{base_key}' is a reserved asset property "
                "and cannot be configured as a dynamic field.",
                status_code=400,
            )

        field_type = (data.field_type or "string").strip().lower()
        description = data.description
        default_value = data.default_value
        options = data.options

        # Generate a unique field key within this Asset Type.
        current_schema = list(asset_type.field_schema or [])

        # Display order must be unique within this Asset Type. If the caller
        # omits it, assign the next order after the current maximum.
        display_order = (
            self._coerce_display_order(data.display_order)
            if data.display_order is not None
            else self._next_display_order(current_schema)
        )
        if display_order is None:
            raise AppException("Display order must be a valid whole number.", status_code=400)
        self._validate_unique_display_order(asset_type, display_order)

        existing_keys = {
            str(field.get("field_key", "")).strip().lower()
            for field in current_schema
            if field.get("field_key")
        }

        field_key = base_key
        counter = 2

        while field_key.lower() in existing_keys:
            suffix = f"_{counter}"
            field_key = f"{base_key[:100 - len(suffix)].rstrip('_')}{suffix}"
            counter += 1
        # Explicitly reject Manufacturer and Model as type-specific dynamic fields
        if field_key in {"manufacturer", "model", "manufacturer_id", "model_id"}:
            raise AppException(
                "Manufacturer and Model are common Asset properties and cannot be configured as type-specific dynamic fields.",
                status_code=400,
            )
        if field_key in RESERVED_FIELD_KEYS:
            raise AppException(
                f"Field key '{field_key}' is a reserved asset property and cannot be configured as a dynamic field.",
                status_code=400,
            )
        field_type = (field_type or "string").strip().lower()

        if field_type not in SUPPORTED_FIELD_TYPES:
            raise AppException(
                f"Unsupported field_type '{field_type}'. Supported types: {', '.join(sorted(SUPPORTED_FIELD_TYPES))}",
                status_code=400,
            )

        if field_type in {"select", "multiselect"}:
            active_opts, all_opts = parse_field_options(options)
            if not all_opts:
                raise AppException(
                    f"Field type '{field_type}' requires non-empty options.",
                    status_code=400,
                )

        if default_value is not None and str(default_value).strip():
            validate_asset_field_value(
                field_key=field_key,
                field_type=field_type,
                value=str(default_value).strip(),
                options=options,
            )

        try:
            # Dynamic table physical column creation
            dyn_table_name = self._ensure_dynamic_table_exists(asset_type)
            add_column_to_dynamic_table(self.db, dyn_table_name, field_key, field_type)

            field_id = generate_uuid()
            now = utc_now()
            schema_entry = {
                "id": str(field_id),
                "asset_type_id": str(asset_type.id),
                "asset_type_name": asset_type.type_name,
                "standard_field_id": None,
                "field_key": field_key,
                "field_label": field_label,
                "field_type": field_type,
                "description": description.strip() if description else None,
                "is_required": bool(data.is_required),
                "is_standard": True,
                "is_active": bool(data.is_active) if data.is_active is not None else True,
                "display_order": display_order,
                "default_value": str(default_value).strip() if default_value else None,
                "options": options,
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
            }

            current_schema.append(schema_entry)
            asset_type.field_schema = current_schema
            flag_modified(asset_type, "field_schema")
            self.repository.update_asset_type(asset_type)

            self.db.commit()

            return AssetTypeFieldResponse(
                id=field_id,
                asset_type_id=asset_type.id,
                asset_type_name=asset_type.type_name,
                standard_field_id=None,
                field_key=field_key,
                field_label=field_label,
                field_type=field_type,
                description=schema_entry["description"],
                is_standard=True,
                is_required=schema_entry["is_required"],
                is_active=schema_entry["is_active"],
                display_order=schema_entry["display_order"],
                default_value=schema_entry["default_value"],
                options=options,
                created_at=now,
                updated_at=now,
            )
        except Exception:
            self.db.rollback()
            raise

    def list_fields_for_asset_type(
        self, asset_type_id: UUID, is_active: bool | None = None
    ) -> list[AssetTypeFieldResponse]:
        asset_type = self.repository.get_asset_type_by_id(asset_type_id)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )

        schema = list(asset_type.field_schema or [])
        if not schema:
            return []

        if is_active is not None:
            schema = [f for f in schema if f.get("is_active") == is_active]
        schema.sort(key=lambda x: (x.get("display_order", 0), str(x.get("created_at", ""))))

        responses = []
        for f in schema:
            fid = UUID(f["id"]) if f.get("id") else generate_uuid()
            std_fid = None
            if f.get("standard_field_id"):
                try:
                    std_fid = UUID(str(f["standard_field_id"]))
                except Exception:
                    std_fid = None
            cat = f.get("created_at")
            uat = f.get("updated_at")
            created_dt = datetime.fromisoformat(cat) if isinstance(cat, str) else (cat or utc_now())
            updated_dt = datetime.fromisoformat(uat) if isinstance(uat, str) else (uat or utc_now())
            responses.append(
                AssetTypeFieldResponse(
                    id=fid,
                    asset_type_id=asset_type.id,
                    asset_type_name=asset_type.type_name,
                    standard_field_id=std_fid,
                    field_key=f["field_key"],
                    field_label=f["field_label"],
                    field_type=f.get("field_type", "string"),
                    description=f.get("description"),
                    is_standard=f.get("is_standard", True),
                    is_required=f.get("is_required", False),
                    is_active=f.get("is_active", True),
                    display_order=f.get("display_order", 0),
                    default_value=f.get("default_value"),
                    options=f.get("options"),
                    created_at=created_dt,
                    updated_at=updated_dt,
                )
            )
        return responses

    
    def list_fields_for_asset_type_paginated(
        self,
        asset_type_id: UUID,
        is_active: bool | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> AssetTypeFieldPageResponse:
        """
        Retrieve paginated field configurations for an Asset Type.

        Fields are stored inside the AssetType.field_schema JSON column,
        so pagination is applied after filtering and sorting.
        """

        all_fields = self.list_fields_for_asset_type(
            asset_type_id=asset_type_id,
            is_active=is_active,
        )

        total = len(all_fields)

        start_index = (page - 1) * page_size
        end_index = start_index + page_size

        paginated_fields = all_fields[start_index:end_index]

        total_pages = (
            (total + page_size - 1) // page_size
            if total > 0
            else 0
        )

        return AssetTypeFieldPageResponse(
            items=paginated_fields,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )


    def get_active_fields_for_asset_type(
        self, asset_type_id: UUID
    ) -> list[AssetTypeFieldResponse]:
        asset_type = self.repository.get_asset_type_by_id(asset_type_id)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )
        if not asset_type.is_active:
            raise AppException(
                f"Asset type '{asset_type.type_name}' is inactive.",
                status_code=400,
            )

        return self.list_fields_for_asset_type(asset_type_id=asset_type_id, is_active=True)

    def get_consolidated_standard_fields(self) -> list[ConsolidatedAssetTypeFieldsResponse]:
        """
        Retrieves consolidated active standard fields for all active Asset Types.
        Reads directly from each Asset Type's field_schema, filters active fields,
        and sorts Asset Types and fields consistently.
        """
        active_asset_types = self.repository.list_asset_types(is_active=True)
        results: list[ConsolidatedAssetTypeFieldsResponse] = []

        for at in active_asset_types:
            schema = list(at.field_schema or [])
            # Filter only active fields
            active_fields = [f for f in schema if f.get("is_active", True) is True]
            # Consistent sort: display_order ascending, then field_label/field_key case-insensitively
            active_fields.sort(
                key=lambda x: (
                    x.get("display_order", 0),
                    (x.get("field_label") or x.get("field_key") or "").strip().lower(),
                )
            )

            field_items: list[AssetTypeStandardFieldItem] = []
            for f in active_fields:
                fid = None
                if f.get("id"):
                    try:
                        fid = UUID(str(f["id"]))
                    except Exception:
                        fid = None

                std_fid = None
                if f.get("standard_field_id"):
                    try:
                        std_fid = UUID(str(f["standard_field_id"]))
                    except Exception:
                        std_fid = None

                created_dt = f.get("created_at")
                if isinstance(created_dt, str):
                    try:
                        created_dt = datetime.fromisoformat(created_dt)
                    except Exception:
                        created_dt = None

                updated_dt = f.get("updated_at")
                if isinstance(updated_dt, str):
                    try:
                        updated_dt = datetime.fromisoformat(updated_dt)
                    except Exception:
                        updated_dt = None

                field_items.append(
                    AssetTypeStandardFieldItem(
                        id=fid,
                        standard_field_id=std_fid,
                        field_key=f["field_key"],
                        field_label=f["field_label"],
                        field_type=f.get("field_type", "string"),
                        description=f.get("description"),
                        is_required=f.get("is_required", False),
                        is_active=True,
                        display_order=f.get("display_order", 0),
                        default_value=f.get("default_value"),
                        options=f.get("options"),
                        created_at=created_dt,
                        updated_at=updated_dt,
                    )
                )

            results.append(
                ConsolidatedAssetTypeFieldsResponse(
                    asset_type_id=at.id,
                    asset_type_name=at.type_name,
                    equipment_category_id=at.equipment_category_id,
                    equipment_category_name=at.equipment_category,
                    fields=field_items,
                )
            )

        return results

    def get_field_mapping_by_id(
        self,
        asset_type_id: UUID,
        field_id: UUID,
    ) -> AssetTypeFieldResponse:
        fields = self.list_fields_for_asset_type(asset_type_id)
        for f in fields:
            if str(f.id) == str(field_id) or str(f.field_key) == str(field_id):
                return f

        asset_type = self.repository.get_asset_type_by_id(asset_type_id)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )
        raise AppException(
            f"Field mapping '{field_id}' not found for asset type '{asset_type_id}'.",
            status_code=404,
        )

    def update_field_mapping(
        self,
        asset_type_id: UUID,
        field_id: UUID,
        data: AssetTypeFieldUpdate,
        current_user: User,
        trace_id: str | None = None,
    ) -> AssetTypeFieldResponse:
        asset_type = self.repository.get_asset_type_by_id(asset_type_id)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )

        update_dict = data.model_dump(exclude_unset=True)

        current_schema = [dict(x) for x in (asset_type.field_schema or [])]
        found_in_schema = False
        target_f_entry = None
        for f in current_schema:
            if str(f.get("id")) == str(field_id) or str(f.get("field_key")) == str(field_id):
                found_in_schema = True
                target_f_entry = f
                if "field_label" in update_dict and update_dict["field_label"]:
                    f["field_label"] = update_dict["field_label"].strip()
                if "description" in update_dict:
                    f["description"] = update_dict["description"].strip() if update_dict["description"] else None
                if "is_required" in update_dict and update_dict["is_required"] is not None:
                    f["is_required"] = bool(update_dict["is_required"])
                if "display_order" in update_dict and update_dict["display_order"] is not None:
                    new_display_order = self._coerce_display_order(
                        update_dict["display_order"]
                    )
                    if new_display_order is None:
                        raise AppException(
                            "Display order must be a valid whole number.",
                            status_code=400,
                        )
                    self._validate_unique_display_order(
                        asset_type,
                        new_display_order,
                        exclude_field_identifier=field_id,
                    )
                    f["display_order"] = new_display_order
                if "default_value" in update_dict:
                    val_str = update_dict["default_value"].strip() if update_dict["default_value"] else None
                    if val_str:
                        validate_asset_field_value(
                            field_key=f.get("field_key", ""),
                            field_type=f.get("field_type", "string"),
                            value=val_str,
                            options=update_dict.get("options", f.get("options")),
                        )
                    f["default_value"] = val_str
                if "options" in update_dict:
                    if f.get("field_type") in {"select", "multiselect"}:
                        active_opts, all_opts = parse_field_options(update_dict["options"])
                        if not all_opts:
                            raise AppException(
                                f"Field type '{f.get('field_type')}' requires non-empty options.",
                                status_code=400,
                            )
                    f["options"] = update_dict["options"]
                if "is_active" in update_dict and update_dict["is_active"] is not None:
                    f["is_active"] = bool(update_dict["is_active"])
                f["updated_at"] = utc_now().isoformat()
                break

        if not found_in_schema:
            raise AppException(
                f"Field mapping '{field_id}' not found for asset type '{asset_type_id}'.",
                status_code=404,
            )

        asset_type.field_schema = current_schema
        flag_modified(asset_type, "field_schema")
        self.repository.update_asset_type(asset_type)

        # Also sync mapping in DB if one exists
        mapping = self.repository.get_field_mapping_by_id(asset_type_id=asset_type_id, field_id=field_id)
        if mapping:
            if "field_label" in update_dict and update_dict["field_label"]:
                mapping.field_label = update_dict["field_label"].strip()
            if "description" in update_dict:
                mapping.description = update_dict["description"].strip() if update_dict["description"] else None
            if "is_required" in update_dict and update_dict["is_required"] is not None:
                mapping.is_required = update_dict["is_required"]
            if "display_order" in update_dict and update_dict["display_order"] is not None:
                mapping.display_order = self._coerce_display_order(
                    update_dict["display_order"]
                )
            if "default_value" in update_dict:
                mapping.default_value = update_dict["default_value"].strip() if update_dict["default_value"] else None
            if "options" in update_dict:
                mapping.options = update_dict["options"]
            if "is_active" in update_dict and update_dict["is_active"] is not None:
                mapping.is_active = update_dict["is_active"]
            mapping.updated_at = utc_now()
            self.repository.update_field_mapping(mapping)

        self.db.commit()
        return self.get_field_mapping_by_id(asset_type_id, field_id)

    def set_field_mapping_status(
        self,
        asset_type_id: UUID,
        field_id: UUID,
        is_active: bool,
        current_user: User,
    ) -> AssetTypeFieldResponse:
        asset_type = self.repository.get_asset_type_by_id(asset_type_id)
        if not asset_type:
            raise AppException(
                f"Asset type '{asset_type_id}' not found.",
                status_code=404,
            )

        current_schema = [dict(x) for x in (asset_type.field_schema or [])]
        found_in_schema = False
        for f in current_schema:
            if str(f.get("id")) == str(field_id) or str(f.get("field_key")) == str(field_id):
                found_in_schema = True
                f["is_active"] = bool(is_active)
                f["updated_at"] = utc_now().isoformat()
                break

        if not found_in_schema:
            raise AppException(
                f"Field mapping '{field_id}' not found for asset type '{asset_type_id}'.",
                status_code=404,
            )

        asset_type.field_schema = current_schema
        flag_modified(asset_type, "field_schema")
        self.repository.update_asset_type(asset_type)

        mapping = self.repository.get_field_mapping_by_id(asset_type_id=asset_type_id, field_id=field_id)
        if mapping:
            mapping.is_active = is_active
            mapping.updated_at = utc_now()
            self.repository.set_field_mapping_status(mapping, is_active)

        self.db.commit()
        return self.get_field_mapping_by_id(asset_type_id, field_id)

    set_field_mapping_active_status = set_field_mapping_status
    def delete_field_mapping(
        self,
        asset_type_id: UUID,
        field_id: UUID,
        current_user: User,
        trace_id: str | None = None,
    ) -> ConfigurationActionResponse:
        asset_type_uuid = (
            UUID(str(asset_type_id))
            if not isinstance(asset_type_id, UUID)
            else asset_type_id
        )
        field_uuid = (
            UUID(str(field_id))
            if not isinstance(field_id, UUID)
            else field_id
        )

        try:
            asset_type = self.repository.get_asset_type_by_id(asset_type_uuid)

            if not asset_type:
                raise AppException(
                    f"Asset type '{asset_type_id}' not found.",
                    status_code=404,
                )

            # Find the field in the asset type schema
            current_schema = list(asset_type.field_schema or [])
            deleted_field_key = None
            field_label = "field"

            for field in current_schema:
                if (
                    str(field.get("id")) == str(field_uuid)
                    or str(field.get("field_key")) == str(field_id)
                ):
                    deleted_field_key = field.get("field_key")
                    field_label = field.get(
                        "field_label",
                        deleted_field_key,
                    )
                    break

            # Check legacy field mapping if not found in JSON schema
            mapping = self.repository.get_field_mapping_by_id_only(
                field_uuid
            )

            if not deleted_field_key and mapping:
                deleted_field_key = mapping.field_key
                field_label = mapping.field_label

            if not deleted_field_key:
                raise AppException(
                    f"Field mapping '{field_id}' not found.",
                    status_code=404,
                )

            # Check whether the physical column contains existing data.
            # Fail closed: database errors must never be treated as zero rows.
            if asset_type.dynamic_table_name:
                from app.modules.assets_configuration.dynamic_tables import (
                    get_table_existing_columns,
                    validate_identifier,
                    validate_dynamic_table_name,
                )

                table_name = validate_dynamic_table_name(asset_type.dynamic_table_name)
                clean_col = sanitize_identifier(deleted_field_key)
                validate_identifier(clean_col, "column name")

                existing_cols = get_table_existing_columns(
                    self.db,
                    table_name,
                )

                if clean_col in existing_cols:
                    connection = self.db.connection()
                    table = Table(
                        quoted_name(table_name, True),
                        MetaData(),
                        autoload_with=connection,
                    )
                    column = table.c[clean_col]
                    check_query = (
                        select(func.count())
                        .select_from(table)
                        .where(
                            column.is_not(None),
                            func.trim(cast(column, CHAR)) != "",
                        )
                    )

                    # Database errors propagate; a failed check is never treated as empty.
                    count = self.db.execute(check_query).scalar() or 0

                    if count > 0:
                        raise AppException(
                            f"Cannot delete field '{deleted_field_key}' "
                            "because existing assets contain data for "
                            "this field. Deactivate the field instead.",
                            status_code=400,
                        )

            # Remove the field from the application schema.
            new_schema = [
                dict(field)
                for field in current_schema
                if str(field.get("id")) != str(field_uuid)
                and field.get("field_key") != deleted_field_key
            ]

            asset_type.field_schema = new_schema
            flag_modified(asset_type, "field_schema")
            self.repository.update_asset_type(asset_type)

            # Remove the legacy mapping if it exists.
            if mapping:
                self.repository.delete_field_mapping(mapping)

            _explicitly_configured_mappings.discard(
                (asset_type_uuid, deleted_field_key)
            )

            # Intentionally retain the physical database column.
            # MySQL DDL operations such as ALTER TABLE DROP COLUMN
            # can implicitly commit and cannot reliably participate
            # in the ORM transaction. The unused column can be
            # cleaned up later through a controlled migration.

            self.db.commit()

            return ConfigurationActionResponse(
                success=True,
                message=(
                    f"Field mapping '{field_label}' removed from "
                    f"asset type '{asset_type.type_name}' successfully."
                ),
            )

        except Exception:
            self.db.rollback()
            raise


    # ==========================================================================
    # REUSABLE STANDARD FIELDS MANAGEMENT
    # ==========================================================================

    def create_standard_field(
        self,
        data: StandardFieldCreate,
        current_user: User,
        trace_id: str | None = None,
    ) -> StandardFieldResponse:
        # Generate Standard Field Key automatically from Field Label.
        base_key = sanitize_identifier(
            generate_field_key(data.field_label)
        )

        validate_identifier(base_key, "field key")

        if base_key in {"manufacturer", "model", "manufacturer_id", "model_id"}:
            raise AppException(
                "Manufacturer and Model are common Asset properties and cannot be configured as reusable standard fields.",
                status_code=400,
            )

        if base_key in RESERVED_FIELD_KEYS:
            raise AppException(
                f"Field key '{base_key}' is a reserved asset property and cannot be configured as a standard field.",
                status_code=400,
            )

        # Generate a unique key across reusable Standard Fields.
        raw_key = base_key
        counter = 2

        while self.repository.get_standard_field_by_key(raw_key):
            suffix = f"_{counter}"
            raw_key = f"{base_key[:100 - len(suffix)].rstrip('_')}{suffix}"
            counter += 1

        f_type = data.field_type.strip().lower()
        if f_type not in SUPPORTED_FIELD_TYPES:
            raise AppException(
                f"Unsupported field_type '{f_type}'. Supported types: {', '.join(sorted(SUPPORTED_FIELD_TYPES))}",
                status_code=400,
            )

        if f_type in {"select", "multiselect"}:
            active_opts, all_opts = parse_field_options(data.options)
            if not all_opts:
                raise AppException(
                    f"Field type '{f_type}' requires non-empty options.",
                    status_code=400,
                )

        if data.default_value is not None and str(data.default_value).strip():
            validate_asset_field_value(
                field_key=raw_key,
                field_type=f_type,
                value=str(data.default_value).strip(),
                options=data.options,
            )

        now = utc_now()
        std_field = AssetTypeStandardField(
            id=generate_uuid(),
            field_key=raw_key,
            field_label=data.field_label.strip(),
            field_type=f_type,
            description=data.description.strip() if data.description else None,
            default_value=str(data.default_value).strip() if data.default_value else None,
            options=data.options,
            is_active=data.is_active,
            created_at=now,
            updated_at=now,
        )

        try:
            self.repository.create_standard_field(std_field)
            self.audit_service.save_log(
                message=f"Standard field '{std_field.field_label}' created successfully",
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="ASSETS_CONFIGURATION",
                entity_type="STANDARD_FIELD",
                entity_id=std_field.id,
                previous_value=None,
                latest_value=json.dumps(model_to_audit_dict(std_field), default=str),
                changes=None,
            )
            self.db.commit()
            self.db.refresh(std_field)
            return StandardFieldResponse.model_validate(std_field)
        except Exception:
            self.db.rollback()
            raise

    def get_standard_field_by_id(self, field_id: UUID) -> StandardFieldResponse:
        field = self.repository.get_standard_field_by_id(field_id)
        if not field:
            raise AppException(
                f"Standard field '{field_id}' not found.",
                status_code=404,
            )
        return StandardFieldResponse.model_validate(field)

    def list_standard_fields(
        self, is_active: bool | None = None
    ) -> list[StandardFieldResponse]:
        fields = self.repository.list_standard_fields(is_active=is_active)
        return [StandardFieldResponse.model_validate(f) for f in fields]

    def update_standard_field(
        self,
        field_id: UUID,
        data: StandardFieldUpdate,
        current_user: User,
        trace_id: str | None = None,
    ) -> StandardFieldResponse:
        field = self.repository.get_standard_field_by_id(field_id)
        if not field:
            raise AppException(
                f"Standard field '{field_id}' not found.",
                status_code=404,
            )

        previous_value = json.dumps(model_to_audit_dict(field), default=str)
        update_dict = data.model_dump(exclude_unset=True)

        if "field_label" in update_dict and update_dict["field_label"]:
            field.field_label = update_dict["field_label"].strip()
        if "description" in update_dict:
            field.description = update_dict["description"].strip() if update_dict["description"] else None
        if "options" in update_dict:
            if field.field_type in {"select", "multiselect"}:
                active_opts, all_opts = parse_field_options(update_dict["options"])
                if not all_opts:
                    raise AppException(
                        f"Field type '{field.field_type}' requires non-empty options.",
                        status_code=400,
                    )
            field.options = update_dict["options"]
        if "default_value" in update_dict:
            val_str = str(update_dict["default_value"]).strip() if update_dict["default_value"] else None
            if val_str:
                validate_asset_field_value(
                    field_key=field.field_key,
                    field_type=field.field_type,
                    value=val_str,
                    options=field.options,
                )
            field.default_value = val_str
        if "is_active" in update_dict and update_dict["is_active"] is not None:
            field.is_active = update_dict["is_active"]

        field.updated_at = utc_now()

        try:
            self.repository.update_standard_field(field)
            self.audit_service.save_log(
                message=f"Standard field '{field.field_label}' updated successfully",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="ASSETS_CONFIGURATION",
                entity_type="STANDARD_FIELD",
                entity_id=field.id,
                previous_value=previous_value,
                latest_value=json.dumps(model_to_audit_dict(field), default=str),
                changes=None,
            )
            self.db.commit()
            self.db.refresh(field)
            return StandardFieldResponse.model_validate(field)
        except Exception:
            self.db.rollback()
            raise

    def set_standard_field_status(
        self,
        field_id: UUID,
        is_active: bool,
        current_user: User,
    ) -> StandardFieldResponse:
        field = self.repository.get_standard_field_by_id(field_id)
        if not field:
            raise AppException(
                f"Standard field '{field_id}' not found.",
                status_code=404,
            )
        previous_value = json.dumps(model_to_audit_dict(field), default=str)
        action = "activated" if is_active else "deactivated"
        field.is_active = is_active
        field.updated_at = utc_now()

        try:
            self.repository.set_standard_field_status(field, is_active)
            self.audit_service.save_log(
                message=f"Standard field '{field.field_label}' {action} successfully",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="ASSETS_CONFIGURATION",
                entity_type="STANDARD_FIELD",
                entity_id=field.id,
                previous_value=previous_value,
                latest_value=json.dumps(model_to_audit_dict(field), default=str),
                changes=None,
            )
            self.db.commit()
            self.db.refresh(field)
            return StandardFieldResponse.model_validate(field)
        except Exception:
            self.db.rollback()
            raise

    def delete_standard_field(
        self,
        field_id: UUID,
        current_user: User,
        trace_id: str | None = None,
    ) -> ConfigurationActionResponse:
        field = self.repository.get_standard_field_by_id(field_id)
        if not field:
            raise AppException(
                f"Standard field '{field_id}' not found.",
                status_code=404,
            )

        # Check if any active asset type is using this standard field
        all_types = self.repository.list_asset_types(is_active=True)
        used_by = []
        for at in all_types:
            for f in (at.field_schema or []):
                if f.get("standard_field_id") == str(field.id) or f.get("field_key") == field.field_key:
                    used_by.append(at.type_name)
                    break

        if used_by:
            raise AppException(
                f"Cannot delete standard field '{field.field_label}'. It is currently used in asset type(s): {', '.join(used_by)}. Please remove the field from those asset types first, or deactivate it.",
                status_code=409,
            )

        previous_value = json.dumps(model_to_audit_dict(field), default=str)
        field_label = field.field_label

        try:
            self.repository.delete_standard_field(field)
            self.audit_service.save_log(
                message=f"Standard field '{field_label}' deleted successfully",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="ASSETS_CONFIGURATION",
                entity_type="STANDARD_FIELD",
                entity_id=field.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )
            self.db.commit()
            return ConfigurationActionResponse(
                success=True,
                message=f"Standard field '{field_label}' deleted successfully.",
            )
        except Exception:
            self.db.rollback()
            raise
