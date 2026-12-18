from uuid import UUID, uuid4
from typing import Any
import csv
from datetime import date, datetime
from io import BytesIO, StringIO
from pathlib import Path
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.access import (
    can_view_all,
    assert_site_visible,
    assert_client_visible,
    assert_asset_visible,
    _is_admin_account,
)
from openpyxl import Workbook, load_workbook
from app.common.utils import generate_uuid, to_timezone, utc_now
from app.core.exceptions import (
    AppException,
    AssetNotFoundException,
    ClientNotFoundException,
    DuplicateAssetException,
    SiteNotFoundException,
)
from app.modules.sites.models import Site
from app.modules.assets_configuration.repository import AssetConfigurationRepository
from app.modules.assets_configuration.validator import validate_asset_field_value, parse_field_options
from app.modules.assets_configuration.constants import CANONICAL_STANDARD_FIELDS, SUPPORTED_FIELD_TYPES
from app.core.database import SessionLocal
from app.modules.assets.models import (
    Asset,
    AssetBulkImportJob,
)
from app.common.file_constants import FileParentType, FilePurpose
from app.modules.assets.repository import AssetRepository
from app.modules.assets.schemas import (
    AssetCreate,
    AssetResponse,
    PaginatedAssetResponse,
    AssetUpdate,
    AssetCustomField,
    BulkImportAcceptedResponse,
    BulkImportDetailsResponse,
    BulkImportError,
    BulkImportFileResponse,
    BulkImportStatusResponse,
    BulkImportAssetItem,
)
from app.modules.files.file_metadata_service import FileMetadataService
from app.modules.upload_policies.service import validate_upload_bytes
from app.modules.sites.repository import SiteRepository
from app.modules.users.models import User
import json
from app.common.minio_service import MinIOService
from app.core.config import settings
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import (
    calculate_changes,
    model_to_audit_dict,
)
from app.modules.files.models import FileMaster
from app.modules.assets.models import Asset, AssetBulkImportJob
from app.modules.assets.repository import (
    AssetRepository,
    AssetBulkImportJobRepository,
)

class AssetService:
    IMPORT_REQUIRED_COLUMNS = {
        "tag",
        "name",
        "type",
        "site_code",
    }

    IMPORT_COLUMNS = {
        "tag",
        "name",
        "type",
        "site_code",
        "area",
        "manufacturer",
        "model",
        "commissioned_on",
        "criticality",
        "voltage",
        "current",
        "rating_kva",
        "load_percent",
    }
    IMPORT_TEMPLATE_COLUMNS = [
        "tag",
        "name",
        "type",
        "site_code",
        "area",
        "manufacturer",
        "model",
        "commissioned_on",
        "criticality",
        "voltage",
        "current",
        "rating_kva",
        "load_percent",
    ]
    def __init__(
        self,
        db: Session,
    ):
        self.db = db
        self.repository = AssetRepository(db)
        self.site_repository = SiteRepository(db)
        self.audit_service = ApplicationLogService(db)
        self.minio_service = MinIOService()
        self.bulk_import_job_repository = AssetBulkImportJobRepository(db)
        self.config_repository = AssetConfigurationRepository(db)

    def _validate_site(
        self,
        site_id: UUID,
        current_user: User | None = None,
    ) -> Site:

        site = self.site_repository.get_by_id(
            site_id
        )

        if site is None or getattr(site, "is_deleted", False):
            raise SiteNotFoundException(
                f"Site '{site_id}' not found"
            )

        if current_user is not None:
            assert_site_visible(self.db, current_user, site.client_id, site.id)

        return site

    def generate_asset_code(
        self,
        site_id: UUID,
        asset_name: str,
        prefix: str = "AST",
        current_user: User | None = None,
    ) -> str:
        site = self._validate_site(site_id, current_user=current_user)
        site_name = (
            getattr(site, "name", None)
            or getattr(site, "site_name", None)
            or getattr(site, "code", None)
            or "SITE"
        )
        return self.repository.generate_asset_code(
            asset_name=asset_name,
            site_name=site_name,
            prefix=prefix,
        )

    def _get_owned_asset(
        self,
        site_id: UUID,
        asset_id: UUID,
    ) -> Asset:

        asset = self.repository.get_by_id(
            asset_id
        )

        if asset is None:
            raise AssetNotFoundException(
                f"Asset '{asset_id}' not found"
            )

        if asset.site_id != site_id:
            raise AssetNotFoundException(
                f"Asset '{asset_id}' does not belong "
                f"to site '{site_id}'"
            )

        return asset

    @staticmethod
    def _format_additional_fields_dict(
        custom_values: dict[str, Any] | None = None,
        custom_fields_list: list[Any] | None = None,
    ) -> dict[str, Any]:
        """
        Formats custom/additional fields into the required dynamic schema:
        { "cooling_type": { "label": "Cooling Type", "type": "select", "value": "ONAN", "options": ["ONAN", "ONAF"] }, ... }
        Preserves all supplied metadata including label, type, value, options, description, and custom properties.
        """
        formatted: dict[str, Any] = {}

        # 1. Process custom_fields_list if present
        if custom_fields_list and isinstance(custom_fields_list, list):
            for cf in custom_fields_list:
                cf_dict = cf.model_dump() if hasattr(cf, "model_dump") else dict(cf)
                fk = (cf_dict.get("field_key") or "").strip()
                if fk:
                    entry = {
                        "label": cf_dict.get("field_label") or fk.replace("_", " ").title(),
                        "type": cf_dict.get("field_type") or "string",
                        "value": cf_dict.get("value"),
                    }
                    if cf_dict.get("options") is not None:
                        entry["options"] = cf_dict.get("options")
                    if cf_dict.get("description") is not None:
                        entry["description"] = cf_dict.get("description")
                    for mk, mv in cf_dict.items():
                        if mk not in entry and mk not in ("field_label", "field_type", "field_key"):
                            entry[mk] = mv
                    formatted[fk] = entry

        # 2. Process custom_values dict if present
        if custom_values and isinstance(custom_values, dict):
            cfs_list = custom_values.get("_custom_fields")
            if cfs_list and isinstance(cfs_list, list):
                for cf in cfs_list:
                    if isinstance(cf, dict):
                        fk = cf.get("field_key")
                        if fk:
                            entry = {
                                "label": cf.get("field_label") or fk.replace("_", " ").title(),
                                "type": cf.get("field_type") or "string",
                                "value": cf.get("value"),
                            }
                            if cf.get("options") is not None:
                                entry["options"] = cf.get("options")
                            if cf.get("description") is not None:
                                entry["description"] = cf.get("description")
                            for mk, mv in cf.items():
                                if mk not in entry and mk not in ("field_label", "field_type", "field_key"):
                                    entry[mk] = mv
                            formatted[fk] = entry

            for k, v in custom_values.items():
                if k == "_custom_fields":
                    continue
                if isinstance(v, dict) and ("label" in v or "type" in v or "value" in v or "options" in v):
                    f_type = v.get("type") or v.get("field_type")
                    if not f_type or f_type == "string":
                        if v.get("options"):
                            f_type = "select"
                        else:
                            f_type = "string"
                    entry = {
                        "label": v.get("label") or v.get("field_label") or k.replace("_", " ").title(),
                        "type": f_type,
                        "value": v.get("value"),
                    }
                    if "options" in v and v.get("options") is not None:
                        entry["options"] = v.get("options")
                    if "description" in v and v.get("description") is not None:
                        entry["description"] = v.get("description")
                    for mk, mv in v.items():
                        if mk not in entry and mk not in ("field_label", "field_type"):
                            entry[mk] = mv
                    formatted[k] = entry
                else:
                    formatted[k] = {
                        "label": k.replace("_", " ").title(),
                        "type": "string",
                        "value": v,
                    }
        return formatted

    @staticmethod
    def _merge_additional_fields(
        existing_fields: dict[str, Any] | None,
        incoming_additional: Any,
        incoming_custom_fields: Any = None,
    ) -> dict[str, Any]:
        """
        Merges partial or complete Additional Fields update into existing Additional Fields metadata.
        Rules:
        1. When an existing Additional Field is updated with only a new value, merge it with existing metadata.
        2. Never infer or replace an existing field's type with 'string' when the request does not provide a type.
        3. Preserve label, type, options, description, and any custom metadata properties.
        4. Other existing Additional Fields not in the request are preserved untouched.
        5. New Additional Fields not previously present are formatted with complete metadata.
        """
        result: dict[str, Any] = {}

        # 1. Start with copy of existing fields
        if existing_fields and isinstance(existing_fields, dict):
            for k, v in existing_fields.items():
                if k == "_custom_fields":
                    continue
                if isinstance(v, dict):
                    entry = dict(v)
                    if entry.get("options") and entry.get("type") in (None, "string"):
                        entry["type"] = "select"
                    result[k] = entry
                else:
                    result[k] = {
                        "label": k.replace("_", " ").title(),
                        "type": "string",
                        "value": v,
                    }

        def _find_key(key: str) -> str | None:
            if key in result:
                return key
            clean_k = key.strip().lower().replace(" ", "_").replace("-", "_")
            for ek in result:
                if ek.strip().lower().replace(" ", "_").replace("-", "_") == clean_k:
                    return ek
            return None

        # 2. Merge incoming_additional dictionary if present
        if incoming_additional and isinstance(incoming_additional, dict):
            # Check for legacy embedded custom fields
            embedded_cfs = incoming_additional.get("_custom_fields")
            if embedded_cfs and isinstance(embedded_cfs, list) and not incoming_custom_fields:
                incoming_custom_fields = embedded_cfs

            for k, raw_val in incoming_additional.items():
                if k == "_custom_fields":
                    continue

                matched_k = _find_key(k)
                if matched_k:
                    # Updating existing field: merge on top of existing metadata!
                    entry = dict(result[matched_k])
                    if isinstance(raw_val, dict):
                        # Value update
                        if "value" in raw_val:
                            entry["value"] = raw_val["value"]

                        # Label update: only if explicitly provided in request and not None
                        new_label = raw_val.get("label") or raw_val.get("field_label")
                        if new_label is not None:
                            entry["label"] = new_label

                        # Type update: ONLY if explicitly specified! Never replace existing type with "string"
                        new_type = raw_val.get("type") or raw_val.get("field_type")
                        if new_type is not None:
                            entry["type"] = new_type

                        # Options update: only if provided and not None
                        if "options" in raw_val and raw_val["options"] is not None:
                            entry["options"] = raw_val["options"]

                        # Description update: only if provided and not None
                        if "description" in raw_val and raw_val["description"] is not None:
                            entry["description"] = raw_val["description"]

                        # Preserve any other custom metadata properties
                        for mk, mv in raw_val.items():
                            if mk not in ("label", "field_label", "type", "field_type", "value", "options", "description"):
                                entry[mk] = mv
                    else:
                        # Scalar update: only value changes, everything else is preserved
                        entry["value"] = raw_val

                    # Ensure type is select if options are present
                    if entry.get("options") and entry.get("type") in (None, "string"):
                        entry["type"] = "select"

                    result[matched_k] = entry
                else:
                    # Brand new field added during update
                    if isinstance(raw_val, dict):
                        f_type = raw_val.get("type") or raw_val.get("field_type")
                        if not f_type or f_type == "string":
                            f_type = "select" if raw_val.get("options") else "string"
                        entry = {
                            "label": raw_val.get("label") or raw_val.get("field_label") or k.replace("_", " ").title(),
                            "type": f_type,
                            "value": raw_val.get("value"),
                        }
                        if "options" in raw_val and raw_val["options"] is not None:
                            entry["options"] = raw_val["options"]
                        if "description" in raw_val and raw_val["description"] is not None:
                            entry["description"] = raw_val["description"]
                        for mk, mv in raw_val.items():
                            if mk not in entry and mk not in ("field_label", "field_type"):
                                entry[mk] = mv
                        result[k] = entry
                    else:
                        result[k] = {
                            "label": k.replace("_", " ").title(),
                            "type": "string",
                            "value": raw_val,
                        }

        # 3. Merge incoming_custom_fields list if present
        if incoming_custom_fields and isinstance(incoming_custom_fields, list):
            for cf in incoming_custom_fields:
                cf_dict = cf.model_dump() if hasattr(cf, "model_dump") else dict(cf)
                fk = (cf_dict.get("field_key") or "").strip()
                if not fk:
                    continue

                if fk in result:
                    entry = dict(result[fk])
                    if "value" in cf_dict:
                        entry["value"] = cf_dict["value"]
                    if cf_dict.get("field_label"):
                        entry["label"] = cf_dict["field_label"]
                    if cf_dict.get("field_type"):
                        entry["type"] = cf_dict["field_type"]
                    if cf_dict.get("options") is not None:
                        entry["options"] = cf_dict["options"]
                    if cf_dict.get("description") is not None:
                        entry["description"] = cf_dict["description"]
                    for mk, mv in cf_dict.items():
                        if mk not in entry and mk not in ("field_key", "field_label", "field_type"):
                            entry[mk] = mv
                    if entry.get("options") and entry.get("type") in (None, "string"):
                        entry["type"] = "select"
                    result[fk] = entry
                else:
                    entry = {
                        "label": cf_dict.get("field_label") or fk.replace("_", " ").title(),
                        "type": cf_dict.get("field_type") or "string",
                        "value": cf_dict.get("value"),
                    }
                    if cf_dict.get("options") is not None:
                        entry["options"] = cf_dict["options"]
                        if entry.get("type") in (None, "string"):
                            entry["type"] = "select"
                    if cf_dict.get("description") is not None:
                        entry["description"] = cf_dict["description"]
                    for mk, mv in cf_dict.items():
                        if mk not in entry and mk not in ("field_key", "field_label", "field_type"):
                            entry[mk] = mv
                    result[fk] = entry

        return result

    def _get_existing_asset_additional_fields(
        self,
        asset: Asset | None,
        asset_type: Any | None = None,
    ) -> dict[str, Any]:
        """
        Loads and merges all existing Additional Fields metadata for an asset from both
        canonical assets.additional_fields and its physical dynamic table record.
        Ensures that rich metadata (label, type, options, description, custom keys)
        is completely preserved, and types with options are correctly typed as 'select'.
        """
        if asset is None:
            return {}

        existing_af: dict[str, Any] = {}

        # 1. From canonical asset.additional_fields (read latest persisted state)
        if asset and asset in self.db:
            try:
                self.db.refresh(asset, ["additional_fields"])
            except Exception:
                pass

        if asset.additional_fields:
            if isinstance(asset.additional_fields, dict):
                existing_af = dict(asset.additional_fields)
            elif isinstance(asset.additional_fields, str):
                try:
                    import json
                    parsed = json.loads(asset.additional_fields)
                    if isinstance(parsed, dict):
                        existing_af = parsed
                except Exception:
                    pass

        # 2. Resolve asset_type if not provided
        if asset_type is None:
            if asset.asset_type_id:
                try:
                    asset_type = self.config_repository.get_asset_type_by_id(asset.asset_type_id)
                except Exception:
                    asset_type = None
            if not asset_type and asset.asset_type and str(asset.asset_type).strip():
                try:
                    asset_type = self.config_repository.get_asset_type_by_name_or_key(str(asset.asset_type).strip())
                except Exception:
                    asset_type = None

        # 3. Query physical dynamic table if available
        dyn_record = None
        if asset_type and asset_type.dynamic_table_name:
            try:
                from app.modules.assets_configuration.dynamic_tables import get_dynamic_asset_record
                dyn_record = get_dynamic_asset_record(self.db, asset_type.dynamic_table_name, asset.id)
            except Exception:
                dyn_record = None
        else:
            # Fallback: check all active asset types that have a dynamic table
            try:
                from app.modules.assets_configuration.dynamic_tables import get_dynamic_asset_record
                all_types = self.config_repository.list_asset_types()
                for at in all_types:
                    if at.dynamic_table_name:
                        rec = get_dynamic_asset_record(self.db, at.dynamic_table_name, asset.id)
                        if rec:
                            dyn_record = rec
                            break
            except Exception:
                pass

        if dyn_record and dyn_record.get("additional_fields"):
            dyn_af = dyn_record["additional_fields"]
            if isinstance(dyn_af, str):
                try:
                    import json
                    dyn_af = json.loads(dyn_af)
                except Exception:
                    dyn_af = None
            if isinstance(dyn_af, dict):
                # Merge dynamic table additional fields into existing_af
                for k, v in dyn_af.items():
                    if k == "_custom_fields":
                        continue
                    if k not in existing_af:
                        existing_af[k] = v
                    elif isinstance(existing_af[k], dict) and isinstance(v, dict):
                        merged_entry = dict(existing_af[k])
                        for prop in ("options", "description", "label"):
                            if (prop not in merged_entry or merged_entry[prop] is None) and (prop in v and v[prop] is not None):
                                merged_entry[prop] = v[prop]
                        dyn_type = v.get("type") or v.get("field_type")
                        cur_type = merged_entry.get("type") or merged_entry.get("field_type")
                        if dyn_type and dyn_type != "string":
                            merged_entry["type"] = dyn_type
                        elif cur_type and cur_type != "string":
                            merged_entry["type"] = cur_type
                        for mk, mv in v.items():
                            if mk not in merged_entry:
                                merged_entry[mk] = mv
                        existing_af[k] = merged_entry
                    elif not isinstance(existing_af[k], dict) and isinstance(v, dict):
                        merged_entry = dict(v)
                        merged_entry["value"] = existing_af[k]
                        existing_af[k] = merged_entry

        return self._format_additional_fields_dict(existing_af) if existing_af else {}

    def _validate_manufacturer_and_model(
        self,
        site_id: UUID,
        manufacturer_id: UUID | str | None = None,
        manufacturer: str | None = None,
        model_id: UUID | str | None = None,
        model: str | None = None,
    ) -> tuple[UUID | None, str | None, UUID | None, str | None]:
        from app.modules.configuration.models import SiteManufacturer, ManufacturerModel
        from sqlalchemy import func

        # 1. Parse and sanitize inputs
        clean_mfg_id: UUID | None = None
        if manufacturer_id is not None:
            if isinstance(manufacturer_id, UUID):
                clean_mfg_id = manufacturer_id
            else:
                try:
                    clean_mfg_id = UUID(str(manufacturer_id).strip())
                except (ValueError, TypeError, AttributeError):
                    raise AppException(f"Invalid manufacturer_id format: '{manufacturer_id}'.", status_code=400)

        clean_model_id: UUID | None = None
        if model_id is not None:
            if isinstance(model_id, UUID):
                clean_model_id = model_id
            else:
                try:
                    clean_model_id = UUID(str(model_id).strip())
                except (ValueError, TypeError, AttributeError):
                    raise AppException(f"Invalid model_id format: '{model_id}'.", status_code=400)

        mfg_str = manufacturer.strip() if manufacturer and str(manufacturer).strip() else None
        model_str = model.strip() if model and str(model).strip() else None

        # Check if mfg_str is a UUID string and clean_mfg_id was not provided
        if clean_mfg_id is None and mfg_str:
            try:
                candidate_uuid = UUID(mfg_str)
                # Check if this matches a SiteManufacturer id
                candidate_rec = self.db.query(SiteManufacturer).filter(SiteManufacturer.id == candidate_uuid).first()
                if candidate_rec:
                    clean_mfg_id = candidate_uuid
                    mfg_str = None
            except (ValueError, TypeError, AttributeError):
                pass

        # Check if model_str is a UUID string and clean_model_id was not provided
        if clean_model_id is None and model_str:
            try:
                candidate_uuid = UUID(model_str)
                candidate_rec = self.db.query(ManufacturerModel).filter(ManufacturerModel.id == candidate_uuid).first()
                if candidate_rec:
                    clean_model_id = candidate_uuid
                    model_str = None
            except (ValueError, TypeError, AttributeError):
                pass

        # 2. Manufacturer Resolution
        resolved_mfg_id: UUID | None = None
        resolved_mfg_name: str | None = None

        if clean_mfg_id is not None:
            mfg_rec = self.db.query(SiteManufacturer).filter(SiteManufacturer.id == clean_mfg_id).first()
            if not mfg_rec:
                raise AppException(f"Manufacturer with id '{clean_mfg_id}' not found.", status_code=404)
            if mfg_rec.site_id != site_id:
                raise AppException(
                    f"Manufacturer '{mfg_rec.name}' is not configured for site '{site_id}'.",
                    status_code=400,
                )
            if not mfg_rec.is_active:
                raise AppException(f"Manufacturer '{mfg_rec.name}' is inactive.", status_code=400)

            if mfg_str and mfg_str.lower() != mfg_rec.name.lower():
                raise AppException(
                    f"Manufacturer name '{mfg_str}' does not match manufacturer_id '{clean_mfg_id}'.",
                    status_code=400,
                )

            resolved_mfg_id = mfg_rec.id
            resolved_mfg_name = mfg_rec.name
        elif mfg_str:
            # Query by case-insensitive name under site
            mfg_rec = (
                self.db.query(SiteManufacturer)
                .filter(
                    SiteManufacturer.site_id == site_id,
                    func.lower(SiteManufacturer.name) == mfg_str.lower(),
                )
                .first()
            )
            if mfg_rec:
                if not mfg_rec.is_active:
                    raise AppException(f"Manufacturer '{mfg_str}' is inactive.", status_code=400)
                resolved_mfg_id = mfg_rec.id
                resolved_mfg_name = mfg_rec.name
            else:
                has_site_mfgs = (
                    self.db.query(SiteManufacturer)
                    .filter(SiteManufacturer.site_id == site_id)
                    .first()
                    is not None
                )
                if has_site_mfgs:
                    raise AppException(
                        f"Manufacturer '{mfg_str}' is not configured for site '{site_id}'.",
                        status_code=400,
                    )
                resolved_mfg_id = None
                resolved_mfg_name = mfg_str

        # 3. Model Resolution & Validation
        has_model_input = (clean_model_id is not None) or (model_str is not None)
        if not has_model_input:
            return resolved_mfg_id, resolved_mfg_name, None, None

        if resolved_mfg_id is None and resolved_mfg_name is None:
            raise AppException(
                "Manufacturer must be provided when specifying a model.",
                status_code=400,
            )

        resolved_model_id: UUID | None = None
        resolved_model_name: str | None = None

        if clean_model_id is not None:
            model_rec = self.db.query(ManufacturerModel).filter(ManufacturerModel.id == clean_model_id).first()
            if not model_rec:
                raise AppException(f"Model with id '{clean_model_id}' not found.", status_code=404)
            if not model_rec.is_active:
                raise AppException(f"Model '{model_rec.name}' is inactive.", status_code=400)
            if resolved_mfg_id is not None and model_rec.manufacturer_id != resolved_mfg_id:
                raise AppException(
                    f"Model '{model_rec.name}' does not belong to manufacturer '{resolved_mfg_name}'.",
                    status_code=400,
                )
            if model_str and model_str.lower() != model_rec.name.lower():
                raise AppException(
                    f"Model name '{model_str}' does not match model_id '{clean_model_id}'.",
                    status_code=400,
                )
            resolved_model_id = model_rec.id
            resolved_model_name = model_rec.name
        elif model_str:
            if resolved_mfg_id is not None:
                model_rec = (
                    self.db.query(ManufacturerModel)
                    .filter(
                        ManufacturerModel.manufacturer_id == resolved_mfg_id,
                        func.lower(ManufacturerModel.name) == model_str.lower(),
                    )
                    .first()
                )
                if model_rec:
                    if not model_rec.is_active:
                        raise AppException(f"Model '{model_str}' is inactive.", status_code=400)
                    resolved_model_id = model_rec.id
                    resolved_model_name = model_rec.name
                else:
                    # Check if model belongs to another manufacturer
                    other = (
                        self.db.query(ManufacturerModel)
                        .filter(func.lower(ManufacturerModel.name) == model_str.lower())
                        .first()
                    )
                    if other:
                        raise AppException(
                            f"Model '{model_str}' does not belong to manufacturer '{resolved_mfg_name}'.",
                            status_code=400,
                        )
                    # Check if manufacturer has configured models
                    has_models = (
                        self.db.query(ManufacturerModel)
                        .filter(ManufacturerModel.manufacturer_id == resolved_mfg_id)
                        .first()
                        is not None
                    )
                    if has_models:
                        raise AppException(
                            f"Model '{model_str}' does not belong to manufacturer '{resolved_mfg_name}'.",
                            status_code=400,
                        )
                    resolved_model_id = None
                    resolved_model_name = model_str
            else:
                other = (
                    self.db.query(ManufacturerModel)
                    .filter(func.lower(ManufacturerModel.name) == model_str.lower())
                    .first()
                )
                if other:
                    parent_mfg = self.db.query(SiteManufacturer).filter(SiteManufacturer.id == other.manufacturer_id).first()
                    if parent_mfg and parent_mfg.name.lower() != (resolved_mfg_name or "").lower():
                        raise AppException(
                            f"Model '{model_str}' does not belong to manufacturer '{resolved_mfg_name}'.",
                            status_code=400,
                        )
                resolved_model_id = None
                resolved_model_name = model_str

        return resolved_mfg_id, resolved_mfg_name, resolved_model_id, resolved_model_name

    def _to_response(
        self_or_asset: Any,
        asset_obj: Asset | None = None,
        prefetched_dyn_record: dict[str, Any] | None = None,
    ) -> AssetResponse:
        if isinstance(self_or_asset, AssetService):
            service = self_or_asset
            asset = asset_obj
        else:
            service = None
            asset = self_or_asset

        if asset is None:
            raise AppException("Asset object cannot be None", status_code=500)

        dyn_record = prefetched_dyn_record
        asset_type = getattr(asset, "dynamic_asset_type", None)

        if service is not None:
            if asset_type is None:
                if asset.asset_type_id:
                    asset_type = service.config_repository.get_asset_type_by_id(
                        asset.asset_type_id
                    )
                elif asset.asset_type and asset.asset_type.strip():
                    asset_type = service.config_repository.get_asset_type_by_name_or_key(
                        asset.asset_type.strip()
                    )

            if dyn_record is None and asset_type and asset_type.dynamic_table_name:
                from app.modules.assets_configuration.dynamic_tables import (
                    get_dynamic_asset_record,
                )

                dyn_record = get_dynamic_asset_record(
                    service.db,
                    asset_type.dynamic_table_name,
                    asset.id,
                )

        merged_additional: dict[str, Any] = {}
        if asset.additional_fields:
            if isinstance(asset.additional_fields, dict):
                merged_additional = dict(asset.additional_fields)
            elif isinstance(asset.additional_fields, str):
                try:
                    import json
                    parsed = json.loads(asset.additional_fields)
                    if isinstance(parsed, dict):
                        merged_additional = parsed
                except Exception:
                    pass

        if dyn_record and dyn_record.get("additional_fields"):
            dyn_af = dyn_record["additional_fields"]
            if isinstance(dyn_af, str):
                try:
                    import json
                    dyn_af = json.loads(dyn_af)
                except Exception:
                    dyn_af = None
            if isinstance(dyn_af, dict):
                for k, v in dyn_af.items():
                    if k in merged_additional and isinstance(merged_additional[k], dict) and isinstance(v, dict):
                        merged_entry = dict(merged_additional[k])
                        merged_entry.update(v)
                        for prop in ("options", "description", "label", "type"):
                            if prop in merged_additional[k] and (prop not in v or v[prop] is None):
                                merged_entry[prop] = merged_additional[k][prop]
                        if merged_additional[k].get("type") and merged_additional[k].get("type") != "string" and v.get("type") == "string":
                            merged_entry["type"] = merged_additional[k]["type"]
                        merged_additional[k] = merged_entry
                    else:
                        merged_additional[k] = v

        # Preserve complete Additional Field metadata (label, type, value, options, description)
        response_additional: dict[str, Any] | None = None
        if merged_additional:
            response_additional = AssetService._format_additional_fields_dict(merged_additional)

        # Extract dynamic standard fields from physical dynamic table
        std_fields_response: dict[str, Any] = {}
        if dyn_record:
            from app.modules.assets_configuration.dynamic_tables import SYSTEM_DYNAMIC_COLUMNS
            for k, v in dyn_record.items():
                if k not in SYSTEM_DYNAMIC_COLUMNS and v is not None:
                    std_fields_response[k] = v

        if asset_type and asset_type.field_schema and isinstance(asset_type.field_schema, list):
            for f in asset_type.field_schema:
                fk = f.get("field_key")
                if fk and fk not in std_fields_response:
                    val = getattr(asset, fk, None)
                    if val is not None:
                        std_fields_response[fk] = val

        # Resolve site_name
        resp_site_name = asset.site.name if getattr(asset, "site", None) else None

        # Resolve manufacturer and model response attributes
        resp_mfg_id = getattr(asset, "manufacturer_id", None)
        resp_mfg_name = (
            asset.site_manufacturer.name
            if getattr(asset, "site_manufacturer", None)
            else getattr(asset, "manufacturer", None)
        )
        resp_model_id = getattr(asset, "model_id", None)
        resp_model_name = (
            asset.manufacturer_model.name
            if getattr(asset, "manufacturer_model", None)
            else getattr(asset, "model", None)
        )

        if resp_mfg_id is None and resp_mfg_name and service is not None:
            # For legacy assets where manufacturer_id is null but string name exists
            from app.modules.configuration.models import SiteManufacturer
            from sqlalchemy import func
            mfg_rec = (
                service.db.query(SiteManufacturer)
                .filter(
                    SiteManufacturer.site_id == asset.site_id,
                    func.lower(SiteManufacturer.name) == resp_mfg_name.strip().lower(),
                    SiteManufacturer.is_active == True,
                )
                .first()
            )
            if mfg_rec:
                resp_mfg_id = mfg_rec.id
                resp_mfg_name = mfg_rec.name

        if resp_model_id is None and resp_model_name and resp_mfg_id is not None and service is not None:
            from app.modules.configuration.models import ManufacturerModel
            from sqlalchemy import func
            model_rec = (
                service.db.query(ManufacturerModel)
                .filter(
                    ManufacturerModel.manufacturer_id == resp_mfg_id,
                    func.lower(ManufacturerModel.name) == resp_model_name.strip().lower(),
                    ManufacturerModel.is_active == True,
                )
                .first()
            )
            if model_rec:
                resp_model_id = model_rec.id
                resp_model_name = model_rec.name

        return AssetResponse(
            id=asset.id,
            site_id=asset.site_id,
            site_name=resp_site_name,
            name=asset.name,
            code=asset.code,
            asset_type=asset.asset_type,
            asset_type_id=asset.asset_type_id,
            asset_type_name=asset.asset_type_name,
            equipment_category=asset.equipment_category,
            equipment_category_id=asset.equipment_category_id,
            manufacturer_id=resp_mfg_id,
            manufacturer=resp_mfg_name,
            manufacturer_name=resp_mfg_name,
            model_id=resp_model_id,
            model=resp_model_name,
            model_name=resp_model_name,
            criticality=asset.criticality,
            standard_fields=std_fields_response or None,
            additional_fields=response_additional or None,
            timezone=asset.timezone,
            file_id=asset.file_id,
            upload_status=asset.upload_status,
            error=asset.error,
            is_active=asset.is_active,
            is_deleted=asset.is_deleted,
            deleted_at=to_timezone(
                asset.deleted_at,
                asset.timezone,
            ) if asset.deleted_at else None,
            created_at=to_timezone(
                asset.created_at,
                asset.timezone,
            ),
            updated_at=to_timezone(
                asset.updated_at,
                asset.timezone,
            ),
        )

    def _resolve_and_validate_asset_fields(
        self,
        asset_type_id: UUID | None,
        asset_type_str: str,
        incoming_fields: dict[str, Any],
        is_new_selection: bool = True,
        is_partial_update: bool = False,
        existing_asset: Asset | None = None,
        per_asset_custom_fields: list[Any] | None = None,
    ) -> tuple[UUID | None, str, dict[str, Any], dict[str, Any] | None]:
        asset_type = None

        # 1. If explicit asset_type_id is supplied, look it up strictly
        if asset_type_id is not None:
            asset_type = self.config_repository.get_asset_type_by_id(asset_type_id)
            if not asset_type:
                raise AppException(f"Asset type '{asset_type_id}' not found.", status_code=404)
            if not asset_type.is_active:
                raise AppException(
                    f"Cannot assign inactive asset type '{asset_type.type_name}'.",
                    status_code=400,
                )

        # 2. If asset_type_id is NOT supplied, attempt lookup by asset_type string
        elif asset_type_str and asset_type_str.strip():
            # For an existing legacy asset with asset_type_id=None, preserve legacy unconfigured
            # behavior during partial updates unless asset_type or asset_type_id was explicitly provided.
            should_lookup_by_name = (
                existing_asset is None
                or existing_asset.asset_type_id is not None
                or "asset_type" in incoming_fields
                or "asset_type_id" in incoming_fields
            )
            if should_lookup_by_name:
                matched = self.config_repository.get_asset_type_by_name_or_key(asset_type_str.strip())
                if matched:
                    if not matched.is_active:
                        raise AppException(
                            f"Cannot assign inactive asset type '{matched.type_name}'.",
                            status_code=400,
                        )
                    asset_type = matched

        # ----------------------------------------------------------------------
        # Case A: Dynamic Configured Asset Type
        # ----------------------------------------------------------------------
        if asset_type is not None:
            resolved_type_id = asset_type.id
            resolved_type_name = asset_type.type_name

            schema_list = list(asset_type.field_schema or [])
            if not schema_list and self.config_repository:
                db_mappings = self.config_repository.list_field_mappings(asset_type.id)
                if db_mappings:
                    schema_list = [
                        {
                            "field_key": m.field_key,
                            "field_label": m.field_label,
                            "field_type": m.field_type,
                            "is_required": m.is_required,
                            "is_active": m.is_active,
                            "options": m.options,
                            "default_value": m.default_value,
                            "display_order": m.display_order,
                        }
                        for m in db_mappings
                    ]

            inactive_field_keys = {
                f["field_key"] for f in schema_list if not f.get("is_active", True)
            }
            active_field_map = {
                f["field_key"]: f for f in schema_list if f.get("is_active", True)
            }
            all_known_schema_keys = {f["field_key"] for f in schema_list}

            raw_std = incoming_fields.get("standard_fields")
            if raw_std and isinstance(raw_std, dict):
                unknown_keys = [k for k in raw_std.keys() if k not in all_known_schema_keys]
                if unknown_keys:
                    raise AppException(
                        f"Unknown standard field(s) for asset type '{resolved_type_name}': {', '.join(unknown_keys)}. Only fields defined in the Asset Type configuration are permitted.",
                        status_code=400,
                    )

            incoming_std = dict(incoming_fields.get("standard_fields") or {})

            # Standard fields come exclusively from the selected Asset Type's field_schema
            for k, v in incoming_fields.items():
                if k not in {"manufacturer", "model"} and k in active_field_map and v is not None and k not in incoming_std:
                    incoming_std[k] = v

            # Check inactive field keys
            for k in inactive_field_keys:
                if k in incoming_std and incoming_std[k] is not None:
                    if is_partial_update and existing_asset is not None:
                        existing_val = getattr(existing_asset, k, None)
                        if existing_val is None and existing_asset.additional_fields:
                            existing_val = existing_asset.additional_fields.get(k)
                        if incoming_std[k] == existing_val:
                            continue
                    raise AppException(
                        f"Field '{k}' is inactive for asset type '{resolved_type_name}'.",
                        status_code=400,
                    )

            is_type_changed = (
                is_partial_update
                and existing_asset is not None
                and (
                    (existing_asset.asset_type_id is not None and resolved_type_id != existing_asset.asset_type_id)
                    or (existing_asset.asset_type and resolved_type_name.lower() != existing_asset.asset_type.lower())
                )
            )

            # Validate active standard fields
            standard_values: dict[str, Any] = {}
            for f_key, f_def in active_field_map.items():
                is_req = f_def.get("is_required", False)
                f_type = f_def.get("field_type", "string")
                f_label = f_def.get("field_label", f_key)
                options = f_def.get("options")
                val = incoming_std.get(f_key)

                was_provided = f_key in incoming_std
                field_is_new = is_new_selection
                if is_type_changed:
                    field_is_new = True
                elif f_key == "condition" and existing_asset is not None:
                    if val == existing_asset.condition:
                        field_is_new = False
                elif is_partial_update and existing_asset is not None:
                    existing_val = getattr(existing_asset, f_key, None)
                    if existing_val is None and existing_asset.additional_fields:
                        existing_val = existing_asset.additional_fields.get(f_key)
                    if not was_provided or val == existing_val:
                        field_is_new = False

                effective_required = is_req
                if is_partial_update and not is_type_changed and existing_asset is not None:
                    if not was_provided and val is None:
                        effective_required = False

                if val is None or (isinstance(val, str) and not val.strip()):
                    if f_def.get("default_value") is not None and not is_partial_update:
                        val = f_def["default_value"]
                        cleaned_val = validate_asset_field_value(
                            field_key=f_key,
                            field_type=f_type,
                            value=val,
                            is_required=effective_required,
                            options=options,
                            is_new_selection=field_is_new,
                        )
                        standard_values[f_key] = cleaned_val
                    elif effective_required:
                        raise AppException(
                            f"Standard field '{f_label}' ({f_key}) is required.",
                            status_code=400,
                        )
                else:
                    cleaned_val = validate_asset_field_value(
                        field_key=f_key,
                        field_type=f_type,
                        value=val,
                        is_required=effective_required,
                        options=options,
                        is_new_selection=field_is_new,
                    )
                    standard_values[f_key] = cleaned_val

            # Process per-asset Additional Fields
            existing_af = self._get_existing_asset_additional_fields(existing_asset, asset_type=asset_type)
            raw_additional = incoming_fields.get("additional_fields")
            raw_cfs = per_asset_custom_fields or incoming_fields.get("custom_fields") or incoming_fields.get("custom_field_definitions")

            if is_partial_update:
                if "additional_fields" not in incoming_fields and not raw_cfs:
                    custom_values = existing_af or None
                else:
                    custom_values = self._merge_additional_fields(
                        existing_fields=existing_af,
                        incoming_additional=raw_additional,
                        incoming_custom_fields=raw_cfs,
                    ) or None
            else:
                custom_values = self._format_additional_fields_dict(raw_additional, raw_cfs) or None

            return resolved_type_id, resolved_type_name, standard_values, custom_values or None

        # ----------------------------------------------------------------------
        # Case B: Legacy Fallback (Unconfigured / Legacy Asset Type)
        # ----------------------------------------------------------------------
        resolved_type_id = None
        resolved_type_name = asset_type_str.strip() if asset_type_str else "Unknown"

        standard_values = {}
        for k in CANONICAL_STANDARD_FIELDS:
            if k in incoming_fields:
                val = incoming_fields[k]
                if k == "condition":
                    cleaned_val = validate_asset_field_value(
                        field_key="condition",
                        field_type="select",
                        value=val,
                        is_required=False,
                        options={
                            "active": ["Normal", "Advisory", "Minor", "Major", "Critical"],
                            "historical": ["Good", "Fair", "Poor"],
                        },
                        is_new_selection=False,
                    )
                    standard_values[k] = cleaned_val
                elif k in {"load", "health_score"}:
                    cleaned_val = validate_asset_field_value(
                        field_key=k,
                        field_type="integer",
                        value=val,
                        is_required=False,
                    )
                    standard_values[k] = cleaned_val
                else:
                    standard_values[k] = val

        existing_af = self._get_existing_asset_additional_fields(existing_asset, asset_type=asset_type)
        raw_additional = incoming_fields.get("additional_fields")
        if raw_additional and not isinstance(raw_additional, dict):
            raise AppException("Field 'additional_fields' must be a dictionary or object.", status_code=400)
        raw_cfs = per_asset_custom_fields or incoming_fields.get("custom_fields") or incoming_fields.get("custom_field_definitions")

        if is_partial_update:
            if "additional_fields" not in incoming_fields and not raw_cfs:
                custom_values = existing_af or None
            else:
                custom_values = self._merge_additional_fields(
                    existing_fields=existing_af,
                    incoming_additional=raw_additional,
                    incoming_custom_fields=raw_cfs,
                ) or None
        else:
            custom_values = self._format_additional_fields_dict(raw_additional, raw_cfs) or None

        return resolved_type_id, resolved_type_name, standard_values, custom_values or None

    def create_asset(
        self,
        site_id: UUID,
        data: AssetCreate,
        trace_id: str,
        current_user: User,
    ) -> AssetResponse:

        site = self._validate_site(site_id, current_user=current_user)
        site_name_for_code = (
            getattr(site, "name", None)
            or getattr(site, "site_name", None)
            or getattr(site, "code", None)
            or "SITE"
        )

        # 1. Equipment Category Resolution & Mismatch Check
        from app.modules.assets_configuration.service import AssetConfigurationService
        config_svc = AssetConfigurationService(self.db)

        incoming_dict = data.model_dump()

        asset_type_str = getattr(data, "asset_type", None) or incoming_dict.get("asset_type")
        if asset_type_str:
            asset_type_str = str(asset_type_str).strip()

        matched_type = None
        if data.asset_type_id:
            matched_type = self.config_repository.get_asset_type_by_id(data.asset_type_id)
        elif asset_type_str:
            matched_type = self.config_repository.get_asset_type_by_name_or_key(asset_type_str)

        eq_cat_name = getattr(data, "equipment_category", None) or incoming_dict.get("equipment_category")
        if eq_cat_name:
            eq_cat_name = str(eq_cat_name).strip()
        eq_cat_id = getattr(data, "equipment_category_id", None) or incoming_dict.get("equipment_category_id")

        if eq_cat_name or eq_cat_id:
            eq_cat_name, eq_cat_id = config_svc._resolve_equipment_category(eq_cat_name, eq_cat_id)

        if matched_type:
            if matched_type.equipment_category:
                if eq_cat_name and eq_cat_name.lower() != matched_type.equipment_category.lower():
                    raise AppException(
                        f"Equipment category '{eq_cat_name}' does not match the configured category '{matched_type.equipment_category}' for asset type '{matched_type.type_name}'.",
                        status_code=400,
                    )
                if eq_cat_id and matched_type.equipment_category_id and eq_cat_id != matched_type.equipment_category_id:
                    raise AppException(
                        f"Equipment category ID '{eq_cat_id}' does not match the configured category ID '{matched_type.equipment_category_id}' for asset type '{matched_type.type_name}'.",
                        status_code=400,
                    )
            if not eq_cat_name and matched_type.equipment_category:
                eq_cat_name = matched_type.equipment_category
                eq_cat_id = matched_type.equipment_category_id

        # 2. Dynamic Field Resolution & Validation (Per-asset custom fields handled strictly on asset)
        per_cfs = (
            getattr(data, "custom_fields", None)
            or getattr(data, "custom_field_definitions", None)
            or incoming_dict.get("custom_fields")
            or incoming_dict.get("custom_field_definitions")
        )
        resolved_type_id, resolved_type_name, std_values, custom_values = (
            self._resolve_and_validate_asset_fields(
                asset_type_id=data.asset_type_id,
                asset_type_str=asset_type_str or (matched_type.type_name if matched_type else ""),
                incoming_fields=incoming_dict,
                is_new_selection=True,
                is_partial_update=False,
                existing_asset=None,
                per_asset_custom_fields=per_cfs,
            )
        )

        # Extract and validate manufacturer and model inputs
        mfg_id_input = (
            getattr(data, "manufacturer_id", None)
            or incoming_dict.get("manufacturer_id")
            or std_values.get("manufacturer_id")
        )
        model_id_input = (
            getattr(data, "model_id", None)
            or incoming_dict.get("model_id")
            or std_values.get("model_id")
        )
        mfg_name_input = (
            getattr(data, "manufacturer", None)
            or incoming_dict.get("manufacturer")
            or std_values.get("manufacturer")
        )
        model_name_input = (
            getattr(data, "model", None)
            or incoming_dict.get("model")
            or std_values.get("model")
        )

        (
            resolved_mfg_id,
            resolved_mfg_name,
            resolved_model_id,
            resolved_model_name,
        ) = self._validate_manufacturer_and_model(
            site_id=site_id,
            manufacturer_id=mfg_id_input,
            manufacturer=mfg_name_input,
            model_id=model_id_input,
            model=model_name_input,
        )
        if resolved_mfg_name is not None:
            std_values["manufacturer"] = resolved_mfg_name
        if resolved_model_name is not None:
            std_values["model"] = resolved_model_name

        # 3. Asset Code Handling & Concurrency-Safe Generation
        # Asset codes are always generated by the backend and are globally unique.
        # Any legacy/client-supplied `code` or `code_prefix` is intentionally ignored.
        is_auto_code = True
        code_prefix = "AST"
        candidate_code = self.repository.generate_asset_code(
            asset_name=data.name,
            site_name=site_name_for_code,
            prefix=code_prefix,
        )

        max_attempts = 20
        for attempt in range(max_attempts):
            try:
                now = utc_now()
                asset = Asset(
                    site_id=site_id,
                    name=data.name,
                    code=candidate_code,
                    asset_type=resolved_type_name,
                    asset_type_id=resolved_type_id,
                    equipment_category=eq_cat_name,
                    equipment_category_id=eq_cat_id,
                    additional_fields=custom_values,
                    area=getattr(data, "area", None) or incoming_dict.get("area") or std_values.get("area"),
                    manufacturer_id=resolved_mfg_id,
                    manufacturer=resolved_mfg_name,
                    model_id=resolved_model_id,
                    model=resolved_model_name,
                    commissioned_date=getattr(data, "commissioned_date", None) or incoming_dict.get("commissioned_date") or std_values.get("commissioned_date"),
                    rating=getattr(data, "rating", None) or incoming_dict.get("rating") or std_values.get("rating"),
                    criticality=getattr(data, "criticality", None) or incoming_dict.get("criticality") or std_values.get("criticality"),
                    condition=getattr(data, "condition", None) or incoming_dict.get("condition") or std_values.get("condition"),
                    voltage=getattr(data, "voltage", None) or incoming_dict.get("voltage") or std_values.get("voltage"),
                    current=getattr(data, "current", None) or incoming_dict.get("current") or std_values.get("current"),
                    load=getattr(data, "load", None) or incoming_dict.get("load") or std_values.get("load"),
                    health_score=getattr(data, "health_score", None) or incoming_dict.get("health_score") or std_values.get("health_score"),
                    last_inspection=getattr(data, "last_inspection", None) or incoming_dict.get("last_inspection") or std_values.get("last_inspection"),
                    description=getattr(data, "description", None) or incoming_dict.get("description") or std_values.get("description"),
                    timezone=data.timezone,
                    is_active=True,
                    is_deleted=False,
                    deleted_at=None,
                    created_at=now,
                    updated_at=now,
                )

                asset = self.repository.create(asset)

                # Physical dynamic table insertion
                if matched_type:
                    if not matched_type.dynamic_table_name:
                        config_svc._ensure_dynamic_table_exists(matched_type)
                    dyn_table_name = matched_type.dynamic_table_name
                    if dyn_table_name:
                        from app.modules.assets_configuration.dynamic_tables import insert_dynamic_asset_record
                        dyn_row = {
                            "id": generate_uuid(),
                            "asset_id": asset.id,
                            "asset_code": asset.code,
                            "site_id": asset.site_id,
                            "asset_type_id": asset.asset_type_id,
                            "additional_fields": custom_values,
                            "created_at": asset.created_at,
                            "updated_at": asset.updated_at,
                        }

                        column_defs = []
                        schema_keys = set()
                        if matched_type.field_schema and isinstance(matched_type.field_schema, list):
                            for f_def in matched_type.field_schema:
                                f_key = f_def.get("field_key")
                                f_type = f_def.get("field_type") or "string"
                                if f_key:
                                    column_defs.append((f_key, f_type))
                                    schema_keys.add(f_key)

                        # Standard fields in dynamic table come exclusively from this Asset Type's schema
                        for k, val in std_values.items():
                            if k in schema_keys and val is not None:
                                dyn_row[k] = val

                        insert_dynamic_asset_record(
                            self.db,
                            dyn_table_name,
                            dyn_row,
                            column_defs=column_defs or None,
                        )

                latest_value = json.dumps(
                    model_to_audit_dict(asset),
                    default=str,
                )

                self.audit_service.save_log(
                    message=f"Asset {asset.name} created successfully",
                    user_name=current_user.email,
                    operation=OperationType.CREATE,
                    module="ASSET_MANAGEMENT",
                    entity_type="ASSET",
                    entity_id=asset.id,
                    previous_value=None,
                    latest_value=latest_value,
                    changes=None,
                )

                self.db.commit()
                self.db.refresh(asset)

                return self._to_response(asset)

            except IntegrityError as exc:
                self.db.rollback()
                integrity_message = str(getattr(exc, "orig", exc)).lower()
                code_collision = "uq_assets_code" in integrity_message

                if code_collision and attempt < max_attempts - 1:
                    candidate_code = self.repository.generate_asset_code(
                        asset_name=data.name,
                        site_name=site_name_for_code,
                        prefix=code_prefix,
                    )
                    continue

                if code_collision:
                    raise DuplicateAssetException(
                        f"Unable to assign a unique asset code for '{data.name}'. Please retry."
                    ) from exc

                # Do not hide unrelated integrity errors as asset-code collisions.
                raise

            except Exception:
                self.db.rollback()
                raise

    def list_assets(
        self,
        site_id: UUID,
        current_user: User,
        page: int | None = None,
        page_size: int = 10,
        search: str | None = None,
        equipment_category: str | None = None,
        equipment_category_id: UUID | None = None,
        asset_type_id: UUID | None = None,
        asset_type: str | None = None,
        manufacturer_id: UUID | None = None,
        model_id: UUID | None = None,
        criticality: str | None = None,
        is_active: bool = True,
        is_deleted: bool = False,
    ) -> list[AssetResponse] | PaginatedAssetResponse:
        self._validate_site(site_id, current_user=current_user)
        return self.list_all_assets(
            current_user=current_user,
            site_id=site_id,
            page=page,
            page_size=page_size,
            search=search,
            equipment_category=equipment_category,
            equipment_category_id=equipment_category_id,
            asset_type_id=asset_type_id,
            asset_type=asset_type,
            manufacturer_id=manufacturer_id,
            model_id=model_id,
            criticality=criticality,
            is_active=is_active,
            is_deleted=is_deleted,
        )

    def search_assets(
        self,
        site_id: UUID,
        current_user: User,
        search: str,
    ) -> list[AssetResponse]:
        self._validate_site(site_id, current_user=current_user)
        res = self.list_assets(
            site_id=site_id,
            current_user=current_user,
            search=search,
        )
        return res.items if isinstance(res, PaginatedAssetResponse) else res

    def _prefetch_dynamic_records(self, assets: list[Asset]) -> dict[UUID, dict[str, Any]]:
        from app.modules.assets_configuration.dynamic_tables import get_dynamic_asset_records_batch
        table_to_asset_ids: dict[str, list[UUID]] = {}
        for a in assets:
            at = getattr(a, "dynamic_asset_type", None)
            if at and at.dynamic_table_name:
                table_to_asset_ids.setdefault(at.dynamic_table_name, []).append(a.id)

        dyn_records_by_asset_id: dict[UUID, dict[str, Any]] = {}
        for tbl_name, aids in table_to_asset_ids.items():
            try:
                records = get_dynamic_asset_records_batch(self.db, tbl_name, aids)
                dyn_records_by_asset_id.update(records)
            except Exception:
                pass
        return dyn_records_by_asset_id

    def list_all_assets(
        self,
        current_user: User,
        page: int | None = None,
        page_size: int = 10,
        search: str | None = None,
        site_id: UUID | None = None,
        equipment_category: str | None = None,
        equipment_category_id: UUID | None = None,
        asset_type_id: UUID | None = None,
        asset_type: str | None = None,
        manufacturer_id: UUID | None = None,
        model_id: UUID | None = None,
        criticality: str | None = None,
        is_active: bool = True,
        is_deleted: bool = False,
    ) -> list[AssetResponse] | PaginatedAssetResponse:
        items, total_count = self.repository.list_assets_filtered(
            current_user=current_user,
            site_id=site_id,
            equipment_category=equipment_category,
            equipment_category_id=equipment_category_id,
            asset_type_id=asset_type_id,
            asset_type=asset_type,
            manufacturer_id=manufacturer_id,
            model_id=model_id,
            criticality=criticality,
            search=search,
            is_active=is_active,
            is_deleted=is_deleted,
            page=page,
            page_size=page_size,
        )

        prefetched_dyn = self._prefetch_dynamic_records(items)
        responses = [
            self._to_response(item, prefetched_dyn_record=prefetched_dyn.get(item.id))
            for item in items
        ]

        if page is not None and page > 0:
            import math
            total_pages = math.ceil(total_count / page_size) if page_size > 0 else 1
            return PaginatedAssetResponse(
                items=responses,
                total_count=total_count,
                current_page=page,
                page_size=page_size,
                total_pages=total_pages,
            )

        return responses


    # def list_assets_by_client(
    #     self,
    #     client_id: UUID,
    #     current_user: User,
    #     is_active: bool = True,
    #     is_deleted: bool = False,
    # ) -> list[AssetResponse]:
    #     from app.core.access import allowed_site_ids
    #     site_ids = allowed_site_ids(self.db, current_user, client_id)
    #     if not site_ids: return []
    #     items = self.repository.list_all_by_client(client_id=client_id)
    #     return [self._to_response(item) for item in items if item.site_id in site_ids]
    #     if not can_view_all(self.db, current_user, "assets"):
    #         if current_user.client_id is None or current_user.client_id != client_id:
    #             return []

    #     items = self.repository.list_all_by_client(
    #         client_id=client_id,
    #         is_active=is_active,
    #         is_deleted=is_deleted,
    #     )

    # return [self._to_response(item) for item in items]
    
    def list_assets_by_client(
        self,
        client_id: UUID,
        current_user: User,
        is_active: bool = True,
        is_deleted: bool = False,
    ) -> list[AssetResponse]:
        from app.core.access import allowed_site_ids

        site_ids = allowed_site_ids(
            self.db,
            current_user,
            client_id,
        )

        if not site_ids:
            return []

        items = self.repository.list_all_by_client(
            client_id=client_id,
            is_active=is_active,
            is_deleted=is_deleted,
        )

        return [
            self._to_response(item)
            for item in items
            if item.site_id in site_ids
        ]

    def search_all_assets(
        self,
        current_user: User,
        search: str,
        asset_type: str | None = None,
        site_id: UUID | None = None,
        criticality: str | None = None,
        asset_type_id: UUID | None = None,
    ) -> list[AssetResponse]:

        search = search.strip()

        if not search:
            return []

        from app.core.access import allowed_client_ids, allowed_site_ids
        sites_allowed = set()
        for cid in allowed_client_ids(self.db, current_user):
            sites_allowed.update(allowed_site_ids(self.db, current_user, cid))
        if not sites_allowed: return []
        items = [item for item in self.repository.search_all(
            search=search, asset_type=asset_type, site_id=site_id,
            criticality=criticality, client_id=None, asset_type_id=asset_type_id
        ) if item.site_id in sites_allowed]

        prefetched_dyn = self._prefetch_dynamic_records(items)
        return [
            self._to_response(item, prefetched_dyn_record=prefetched_dyn.get(item.id))
            for item in items
        ]

    def get_asset(
        self,
        site_id: UUID,
        asset_id: UUID,
        current_user: User,
    ) -> AssetResponse:

        self._validate_site(site_id, current_user=current_user)

        asset = self._get_owned_asset(
            site_id,
            asset_id,
        )

        return self._to_response(asset)

    def get_asset_by_id(
        self,
        asset_id: UUID,
        current_user: User,
        include_deleted: bool = False,
    ) -> AssetResponse:

        asset = (
            self.repository.get_by_id_including_deleted(asset_id)
            if include_deleted
            else self.repository.get_by_id(asset_id)
        )

        if asset is None:
            raise AssetNotFoundException(
                f"Asset '{asset_id}' not found"
            )

        if not _is_admin_account(self.db, current_user):
            site = self.site_repository.get_by_id(
                asset.site_id
            )
            if site is None:
                raise AssetNotFoundException(
                    f"Asset '{asset_id}' not found"
                )

            try:
                assert_asset_visible(
                    self.db,
                    current_user,
                    site.client_id,
                    site.id,
                    asset.id,
                )
            except (SiteNotFoundException, ClientNotFoundException):
                raise AssetNotFoundException(
                    f"Asset '{asset_id}' not found"
                )

        return self._to_response(asset)

    def update_asset(
        self,
        site_id: UUID,
        asset_id: UUID,
        data: AssetUpdate,
        trace_id: str,
        current_user: User,
    ) -> AssetResponse:

        self._validate_site(site_id, current_user=current_user)

        asset = self._get_owned_asset(
            site_id,
            asset_id,
        )

        update_data = data.model_dump(
            exclude_unset=True,
        )
        # Activation and soft deletion have dedicated lifecycle operations.
        # They must not be changed through the general asset-details PUT.
        for protected_field in ("code", "is_active", "is_deleted", "deleted_at"):
            update_data.pop(protected_field, None)

        target_type_id = update_data.get("asset_type_id", asset.asset_type_id)
        target_type_str = update_data.get("asset_type", asset.asset_type)

        from app.modules.assets_configuration.service import AssetConfigurationService
        config_svc = AssetConfigurationService(self.db)

        # Matched asset type
        matched_type = None
        if target_type_id:
            matched_type = self.config_repository.get_asset_type_by_id(target_type_id)
        elif target_type_str and target_type_str.strip():
            matched_type = self.config_repository.get_asset_type_by_name_or_key(target_type_str.strip())

        new_eq_cat = update_data.get("equipment_category")
        new_eq_cat_id = update_data.get("equipment_category_id")

        if new_eq_cat is not None or new_eq_cat_id is not None:
            new_eq_cat, new_eq_cat_id = config_svc._resolve_equipment_category(new_eq_cat, new_eq_cat_id)

        category_or_type_changed = any(
            field in update_data
            for field in (
                "asset_type_id",
                "asset_type",
                "equipment_category",
                "equipment_category_id",
            )
        )
        if matched_type and category_or_type_changed:
            check_cat = new_eq_cat if new_eq_cat is not None else asset.equipment_category
            check_cat_id = new_eq_cat_id if new_eq_cat_id is not None else asset.equipment_category_id
            if matched_type.equipment_category and check_cat:
                if check_cat.lower() != matched_type.equipment_category.lower():
                    raise AppException(
                        f"Equipment category '{check_cat}' does not match the configured category '{matched_type.equipment_category}' for asset type '{matched_type.type_name}'.",
                        status_code=400,
                    )
            if matched_type.equipment_category_id and check_cat_id:
                if check_cat_id != matched_type.equipment_category_id:
                    raise AppException(
                        f"Equipment category ID '{check_cat_id}' does not match the configured category ID '{matched_type.equipment_category_id}' for asset type '{matched_type.type_name}'.",
                        status_code=400,
                    )
            if "asset_type_id" in update_data and "equipment_category" not in update_data:
                new_eq_cat = matched_type.equipment_category
                new_eq_cat_id = matched_type.equipment_category_id

        resolved_type_id, resolved_type_name, std_values, custom_values = (
            self._resolve_and_validate_asset_fields(
                asset_type_id=target_type_id,
                asset_type_str=target_type_str,
                incoming_fields=update_data,
                is_new_selection=True,
                is_partial_update=True,
                existing_asset=asset,
                per_asset_custom_fields=getattr(data, "custom_fields", None) or update_data.get("custom_fields"),
            )
        )

        # Validate manufacturer and model if updated or specified
        mfg_keys = {"manufacturer_id", "manufacturer", "model_id", "model"}
        has_mfg_update = any(k in update_data for k in mfg_keys) or any(k in std_values for k in mfg_keys)

        if has_mfg_update:
            # Check if manufacturer is being explicitly cleared
            clear_mfg = False
            if "manufacturer_id" in update_data and update_data["manufacturer_id"] is None:
                clear_mfg = True
            elif "manufacturer" in update_data and update_data["manufacturer"] in (None, ""):
                clear_mfg = True

            if clear_mfg:
                target_mfg_id = None
                target_mfg_name = None
            elif "manufacturer_id" in update_data or "manufacturer_id" in std_values:
                target_mfg_id = update_data.get("manufacturer_id") or std_values.get("manufacturer_id")
                target_mfg_name = update_data.get("manufacturer") or std_values.get("manufacturer")
            elif "manufacturer" in update_data or "manufacturer" in std_values:
                target_mfg_id = None
                target_mfg_name = update_data.get("manufacturer") or std_values.get("manufacturer")
            else:
                target_mfg_id = asset.manufacturer_id
                target_mfg_name = asset.manufacturer

            # Model handling
            clear_model = clear_mfg
            if not clear_model:
                if "model_id" in update_data and update_data["model_id"] is None:
                    clear_model = True
                elif "model" in update_data and update_data["model"] in (None, ""):
                    clear_model = True

            if clear_model:
                target_model_id = None
                target_model_name = None
            elif "model_id" in update_data or "model_id" in std_values:
                target_model_id = update_data.get("model_id") or std_values.get("model_id")
                target_model_name = update_data.get("model") or std_values.get("model")
            elif "model" in update_data or "model" in std_values:
                target_model_id = None
                target_model_name = update_data.get("model") or std_values.get("model")
            else:
                # Keep the current model only if the manufacturer is unchanged.
                manufacturer_changed = (
                    str(target_mfg_id or "") != str(asset.manufacturer_id or "")
                    or (target_mfg_name or "").strip().lower() != (asset.manufacturer or "").strip().lower()
                )
                if manufacturer_changed:
                    target_model_id = None
                    target_model_name = None
                else:
                    target_model_id = asset.model_id
                    target_model_name = asset.model

            if clear_mfg:
                resolved_mfg_id = None
                resolved_mfg_name = None
                resolved_model_id = None
                resolved_model_name = None
            else:
                (
                    resolved_mfg_id,
                    resolved_mfg_name,
                    resolved_model_id,
                    resolved_model_name,
                ) = self._validate_manufacturer_and_model(
                    site_id=site_id,
                    manufacturer_id=target_mfg_id,
                    manufacturer=target_mfg_name,
                    model_id=target_model_id,
                    model=target_model_name,
                )

            asset.manufacturer_id = resolved_mfg_id
            asset.manufacturer = resolved_mfg_name
            asset.model_id = resolved_model_id
            asset.model = resolved_model_name

            std_values["manufacturer"] = resolved_mfg_name
            std_values["model"] = resolved_model_name

        try:
            # Capture state BEFORE modification
            previous_value = json.dumps(
                model_to_audit_dict(asset),
                default=str,
            )

            asset.asset_type = resolved_type_name
            asset.asset_type_id = resolved_type_id
            asset.additional_fields = custom_values
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(asset, "additional_fields")
            if new_eq_cat is not None:
                asset.equipment_category = new_eq_cat
            if new_eq_cat_id is not None:
                asset.equipment_category_id = new_eq_cat_id

            for field, value in update_data.items():
                if field in {"asset_type", "asset_type_id", "additional_fields", "standard_fields", "id", "site_id", "created_at", "updated_at", "manufacturer_id", "manufacturer", "model_id", "model"}:
                    continue
                if field in std_values:
                    setattr(asset, field, std_values[field])
                elif hasattr(Asset, field):
                    setattr(asset, field, value)

            for k, val in std_values.items():
                if hasattr(Asset, k) and k not in {"id", "site_id", "created_at", "updated_at", "code", "manufacturer_id", "manufacturer", "model_id", "model"}:
                    setattr(asset, k, val)

            asset.updated_at = utc_now()

            self.repository.update(asset)

            # Physical dynamic table synchronization
            if matched_type:
                if not matched_type.dynamic_table_name:
                    config_svc._ensure_dynamic_table_exists(matched_type)
                dyn_table_name = matched_type.dynamic_table_name
                if dyn_table_name:
                    from app.modules.assets_configuration.dynamic_tables import (
                        get_dynamic_asset_record,
                        insert_dynamic_asset_record,
                        update_dynamic_asset_record,
                    )
                    dyn_update = {
                        "asset_code": asset.code,
                        "asset_type_id": asset.asset_type_id,
                        "additional_fields": custom_values,
                        "updated_at": asset.updated_at,
                    }
                    column_defs = []
                    schema_keys = set()
                    if matched_type.field_schema and isinstance(matched_type.field_schema, list):
                        for f_def in matched_type.field_schema:
                            f_key = f_def.get("field_key")
                            f_type = f_def.get("field_type") or "string"
                            if f_key:
                                column_defs.append((f_key, f_type))
                                schema_keys.add(f_key)

                    # Standard fields updated in dynamic table come exclusively from this Asset Type's schema
                    for k, val in std_values.items():
                        if k in schema_keys and val is not None:
                            dyn_update[k] = val

                    existing_dyn = get_dynamic_asset_record(self.db, dyn_table_name, asset.id)
                    if existing_dyn:
                        update_dynamic_asset_record(
                            self.db,
                            dyn_table_name,
                            asset.id,
                            dyn_update,
                            column_defs=column_defs or None,
                        )
                    else:
                        dyn_update["id"] = generate_uuid()
                        dyn_update["asset_id"] = asset.id
                        dyn_update["site_id"] = asset.site_id
                        dyn_update["created_at"] = asset.created_at
                        insert_dynamic_asset_record(
                            self.db,
                            dyn_table_name,
                            dyn_update,
                            column_defs=column_defs or None,
                        )

            # Capture state AFTER modification
            latest_value = json.dumps(
                model_to_audit_dict(asset),
                default=str,
            )

            changes = calculate_changes(
                previous_value,
                latest_value,
            )

            self.audit_service.save_log(
                message=f"Asset {asset.name} updated successfully",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="ASSET_MANAGEMENT",
                entity_type="ASSET",
                entity_id=asset.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(asset)

            return self._to_response(asset)

        except Exception:
            self.db.rollback()
            raise

    def update_asset_status(
        self,
        site_id: UUID,
        asset_id: UUID,
        is_active: bool,
        current_user: User,
    ) -> AssetResponse:
        """Activate or deactivate an asset without soft-deleting it."""
        self._validate_site(site_id, current_user=current_user)

        asset = self.repository.get_by_id_including_deleted(asset_id)
        if asset is None or asset.site_id != site_id:
            raise AssetNotFoundException(
                f"Asset '{asset_id}' not found for site '{site_id}'"
            )

        if asset.is_deleted:
            raise AppException(
                "A soft-deleted asset cannot be activated or deactivated. "
                "Deleted assets must be restored through the deletion-recovery workflow.",
                status_code=409,
            )

        if asset.is_active == is_active:
            return self._to_response(asset)

        try:
            previous_value = json.dumps(
                model_to_audit_dict(asset),
                default=str,
            )

            asset.is_active = is_active
            asset.updated_at = utc_now()
            self.repository.update(asset)

            latest_value = json.dumps(
                model_to_audit_dict(asset),
                default=str,
            )
            changes = calculate_changes(previous_value, latest_value)
            action = "activated" if is_active else "deactivated"

            self.audit_service.save_log(
                message=f"Asset {asset.name} {action} successfully",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="ASSET_MANAGEMENT",
                entity_type="ASSET",
                entity_id=asset.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(asset)
            return self._to_response(asset)

        except Exception:
            self.db.rollback()
            raise

    def delete_asset(
        self,
        site_id: UUID,
        asset_id: UUID,
        current_user: User,
    ) -> None:

        self._validate_site(site_id, current_user=current_user)

        asset = self._get_owned_asset(
            site_id,
            asset_id,
        )

        try:
            # Capture state BEFORE soft delete
            previous_value = json.dumps(
                model_to_audit_dict(asset),
                default=str,
            )

            self.repository.soft_delete(asset)

            self.audit_service.save_log(
                message=f"Asset {asset.name} deleted successfully",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="ASSET_MANAGEMENT",
                entity_type="ASSET",
                entity_id=asset.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()

        except Exception:
            self.db.rollback()
            raise


    def upload_bulk_import_file(
        self,
        file_name: str,
        file_data: bytes,
        content_type: str,
        current_user: User,
        scan_sha256: str,
    ) -> BulkImportAcceptedResponse:
        """
        Upload the source file and register the import.
        Row processing is scheduled separately by the router.
        """
        safe_file_name = Path(file_name).name

        if not safe_file_name:
            raise ValueError("A valid file name is required.")

        validate_upload_bytes(
            self.db,
            file_name=safe_file_name,
            content_type=content_type,
            content=file_data,
            category_key="ASSET_IMPORT",
        )
        extension = Path(safe_file_name).suffix.lower()

        if not file_data:
            raise ValueError("The uploaded file is empty.")
        # Reject duplicate file content before storing anything.
        existing_file = (
            self.db.query(FileMaster)
            .filter(
                FileMaster.parent_type == FileParentType.ASSETS.value,
                FileMaster.purpose == FilePurpose.BULK_IMPORT.value,
                FileMaster.scan_sha256 == scan_sha256,
                FileMaster.is_deleted.is_(False),
            )
            .first()
        )

        if existing_file:
            raise ValueError("This file has already been uploaded.")

        object_name = (
            f"{settings.MINIO_ASSET_IMPORT_FOLDER}/"
            f"{uuid4()}_{safe_file_name}"
        )

        # Parse the source file and validate its headers.
        # Actual asset insertion happens in the background worker.
        if extension == ".csv":
            rows, parse_errors = self._parse_csv(file_data)
        else:
            rows, parse_errors = self._parse_xlsx(file_data)

        if parse_errors:
            messages = [
                f"Row {error.row}, {error.field}: {error.message}"
                for error in parse_errors
            ]
            raise ValueError(
                "The file could not be parsed. "
                "Correct the following errors and retry: "
                + "; ".join(messages)
            )

        if not rows:
            raise ValueError(
                "The uploaded file contains no asset rows."
            )

        uploaded_to_minio = False

        try:
            # 1. Store the original file in MinIO
            self.minio_service.upload_file(
                file_name=object_name,
                file_data=file_data,
                content_type=content_type,
            )
            uploaded_to_minio = True

            # 2. Register the uploaded file in file_master as CLEAN (since pre-scan passed)
            file_record = FileMetadataService.record_upload(
                self.db,
                parent_type=FileParentType.ASSETS,
                parent_id=None,
                purpose=FilePurpose.BULK_IMPORT.value,
                file_name=safe_file_name,
                mime_type=content_type,
                file_size=len(file_data),
                storage_path=object_name,
                uploaded_by=current_user.id,
                scan_status="CLEAN",
                scan_sha256=scan_sha256,
            )
            self.db.flush()

            file_id = file_record.id

            # 3. Create tracking record in asset_bulk_import_jobs
            now = utc_now()
            job = AssetBulkImportJob(
                id=file_id,
                total_rows=len(rows),
                processed_rows=0,
                success_count=0,
                error_count=0,
                status="INPROGRESS",
                created_at=now,
                updated_at=now,
            )
            self.db.add(job)
            self.db.commit()

            return BulkImportAcceptedResponse(
                success=True,
                message=(
                    "Asset file uploaded successfully. "
                    "Background processing has been accepted."
                ),
                file_id=file_id,
                file_name=safe_file_name,
                total_rows=len(rows),
                status="INPROGRESS",
            )

        except Exception as exc:
            self.db.rollback()
            logger.exception("Failed during bulk import registration: %s", exc)
            raise


    def _parse_csv(
        self,
        file_data: bytes,
    ) -> tuple[list[dict], list[BulkImportError]]:

        errors: list[BulkImportError] = []

        try:
            text = file_data.decode("utf-8-sig")
        except UnicodeDecodeError:
            errors.append(
                BulkImportError(
                    row=1,
                    field="file",
                    message="CSV file must be UTF-8 encoded.",
                )
            )
            return [], errors

        reader = csv.DictReader(StringIO(text))

        if not reader.fieldnames:
            errors.append(
                BulkImportError(
                    row=1,
                    field="header",
                    message="CSV file must contain a header row.",
                )
            )
            return [], errors

        headers = {
            header.strip().lower()
            for header in reader.fieldnames
            if header
        }

        missing_columns = (
            self.IMPORT_REQUIRED_COLUMNS - headers
        )

        for column in sorted(missing_columns):
            errors.append(
                BulkImportError(
                    row=1,
                    field=column,
                    message=f"Required column '{column}' is missing.",
                )
            )

        if errors:
            return [], errors

        rows = []

        for row_number, row in enumerate(reader, start=2):
            normalized_row = {}

            for key, value in row.items():
                if key is None:
                    continue

                normalized_key = key.strip().lower()

                if normalized_key in self.IMPORT_COLUMNS:
                    normalized_row[normalized_key] = (
                        value.strip()
                        if isinstance(value, str)
                        else value
                    )

            normalized_row["_row_number"] = row_number
            rows.append(normalized_row)

        return rows, errors

    def _parse_xlsx(
        self,
        file_data: bytes,
    ) -> tuple[list[dict], list[BulkImportError]]:

        errors: list[BulkImportError] = []

        try:
            workbook = load_workbook(
                filename=BytesIO(file_data),
                read_only=True,
                data_only=True,
            )
        except Exception as exc:
            errors.append(
                BulkImportError(
                    row=1,
                    field="file",
                    message=f"Unable to read Excel file: {exc}",
                )
            )
            return [], errors

        worksheet = workbook.active

        rows_iterator = worksheet.iter_rows(values_only=True)

        try:
            header_row = next(rows_iterator)
        except StopIteration:
            errors.append(
                BulkImportError(
                    row=1,
                    field="header",
                    message="Excel file is empty.",
                )
            )
            return [], errors

        headers = [
            str(value).strip().lower()
            if value is not None
            else ""
            for value in header_row
        ]

        header_set = {
            header
            for header in headers
            if header
        }

        missing_columns = (
            self.IMPORT_REQUIRED_COLUMNS - header_set
        )

        for column in sorted(missing_columns):
            errors.append(
                BulkImportError(
                    row=1,
                    field=column,
                    message=f"Required column '{column}' is missing.",
                )
            )

        if errors:
            return [], errors

        rows = []

        for row_number, values in enumerate(
            rows_iterator,
            start=2,
        ):
            normalized_row = {}

            for index, value in enumerate(values):
                if index >= len(headers):
                    continue

                header = headers[index]

                if header in self.IMPORT_COLUMNS:
                    if isinstance(value, str):
                        value = value.strip()

                    normalized_row[header] = value

            normalized_row["_row_number"] = row_number
            rows.append(normalized_row)

        workbook.close()

        return rows, errors

    def _validate_import_rows(
        self,
        rows: list[dict],
        resolved_site_ids: dict[int, UUID],
    ) -> list[BulkImportError]:

        errors: list[BulkImportError] = []

        seen_codes: set[tuple[UUID, str]] = set()

        for row in rows:
            row_number = row["_row_number"]

            # -------------------------
            # Required fields
            # -------------------------

            required_fields = {
                "tag": row.get("tag"),
                "name": row.get("name"),
                "type": row.get("type"),
                "site_code": row.get("site_code"),
            }

            for field, value in required_fields.items():

                if value is None or str(value).strip() == "":
                    errors.append(
                        BulkImportError(
                            row=row_number,
                            field=field,
                            message=f"{field} is required.",
                        )
                    )

            # Stop this row here if required values are missing
            if any(
                value is None or str(value).strip() == ""
                for value in required_fields.values()
            ):
                continue

            # Resolve site_code to the internal site UUID
            site_code = str(row["site_code"]).strip()

            try:
                site = self.site_repository.get_by_code(site_code)
            except ValueError as exc:
                errors.append(
                    BulkImportError(
                        row=row_number,
                        field="site_code",
                        message=str(exc),
                    )
                )
                continue

            if site is None:
                errors.append(
                    BulkImportError(
                        row=row_number,
                        field="site_code",
                        message=f"Site code '{site_code}' not found.",
                    )
                )
                continue

            site_id = site.id
            resolved_site_ids[row_number] = site_id


            # -------------------------
            # String length validation
            # -------------------------

            max_lengths = {
                "tag": 100,
                "name": 150,
                "type": 100,
                "area": 150,
                "manufacturer": 150,
                "model": 150,
                "rating_kva": 100,
                "criticality": 50,
                "voltage": 50,
                "current": 50,
            }

            for field, max_length in max_lengths.items():

                value = row.get(field)

                if value is not None:
                    value = str(value).strip()

                    if len(value) > max_length:
                        errors.append(
                            BulkImportError(
                                row=row_number,
                                field=field,
                                message=(
                                    f"{field} must not exceed "
                                    f"{max_length} characters."
                                ),
                            )
                        )

            # -------------------------
            # Date validation
            # -------------------------

            commissioned_on = row.get(
                "commissioned_on"
            )

            if commissioned_on not in (
                None,
                "",
            ):

                if isinstance(
                    commissioned_on,
                    datetime,
                ):
                    commissioned_on = commissioned_on.date()

                elif isinstance(
                    commissioned_on,
                    str,
                ):
                    try:
                        date.fromisoformat(
                            commissioned_on.strip()
                        )
                    except ValueError:
                        errors.append(
                            BulkImportError(
                                row=row_number,
                                field="commissioned_on",
                                message=(
                                    "commissioned_on must use "
                                    "YYYY-MM-DD format."
                                ),
                            )
                        )

            # -------------------------
            # Load validation
            # -------------------------

            load_percent = row.get(
                "load_percent"
            )

            if load_percent not in (
                None,
                "",
            ):

                try:
                    load_value = int(
                        float(load_percent)
                    )

                    if not 0 <= load_value <= 100:
                        raise ValueError

                except (ValueError, TypeError):
                    errors.append(
                        BulkImportError(
                            row=row_number,
                            field="load_percent",
                            message=(
                                "load_percent must be a number "
                                "between 0 and 100."
                            ),
                        )
                    )

            # -------------------------
            # Duplicate in same file
            # -------------------------

            code = str(row["tag"]).strip()

            key = code.lower()

            if key in seen_codes:
                errors.append(
                    BulkImportError(
                        row=row_number,
                        field="tag",
                        message=(
                            f"Duplicate asset code/tag '{code}' "
                            f"within this import file."
                        ),
                    )
                )
            else:
                seen_codes.add(key)

            # -------------------------
            # Duplicate in database
            # -------------------------

            existing = self.repository.get_by_code(code)

            if existing:
                errors.append(
                    BulkImportError(
                        row=row_number,
                        field="tag",
                        message=(
                            f"Asset code/tag '{code}' is already used by another asset."
                        ),
                    )
                )

        return errors
    def list_bulk_import_files(
        self,
        current_user: User,
    ) -> list[BulkImportFileResponse]:
        records = self.repository.list_import_files()
        results: list[BulkImportFileResponse] = []

        for record in records:
            job = self.bulk_import_job_repository.get_by_id(record.id)
            counts = self.repository.get_import_counts(record.id)

            total = job.total_rows if job is not None else sum(counts.values())
            success_count = job.success_count if job is not None else counts["SUCCESS"]
            error_count = job.error_count if job is not None else counts["ERROR"]
            inprogress_count = max(
                0, total - success_count - error_count
            )
            new_count = 0
            success_count = counts["SUCCESS"]
            error_count = counts["ERROR"]
            inprogress_count = counts["INPROGRESS"]
            new_count = counts["NEW"]

            # Derive status dynamically
            if inprogress_count > 0 or new_count > 0:
                status = "INPROGRESS"
            elif total > 0 and error_count == 0:
                status = "SUCCESS"
            elif total > 0 and success_count > 0 and error_count > 0:
                status = "COMPLETED_WITH_ERRORS"
            elif total > 0 and success_count == 0:
                status = "FAILED"
            else:
                # 0 rows created (e.g. header parse error or invalid format)
                status = "FAILED"

            results.append(
                BulkImportFileResponse(
                    file_id=record.id,
                    file_name=record.file_name,
                    uploaded_at=record.created_at,
                    total_rows=total,
                    success_count=success_count,
                    error_count=error_count,
                    inprogress_count=inprogress_count,
                    new_count=new_count,
                    status=status,
                )
            )

        return results

    @staticmethod
    def build_bulk_import_template() -> BytesIO:
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "Assets"

        worksheet.append(AssetService.IMPORT_TEMPLATE_COLUMNS)
        worksheet.append([
            "ASSET-001",
            "Example Motor",
            "Motor",
            "YOUR-SITE-CODE",
            "Production Area",
            "Example Manufacturer",
            "Model-X",
            "2025-01-15",
            "High",
            "415 V",
            "10 A",
            25,
            75,
        ])

        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = worksheet.dimensions

        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        workbook.close()
        return output
    def get_bulk_import_status(
        self,
        file_id: UUID,
        current_user: User,
    ) -> BulkImportStatusResponse:
        file_record = self.repository.get_import_file(file_id)

        if file_record is None:
            raise AssetNotFoundException(
                f"Bulk-import file '{file_id}' was not found."
            )

        job = self.bulk_import_job_repository.get_by_id(file_id)

        if job is None:
            raise AssetNotFoundException(
                f"Bulk-import job '{file_id}' was not found."
            )

        # Read persisted progress from the job table.
        total_rows = job.total_rows
        processed_rows = job.processed_rows
        success_count = job.success_count
        error_count = job.error_count

        # Derive progress from persisted counters.
        progress_percent = (
            round(min(processed_rows, total_rows) / total_rows * 100, 2)
            if total_rows > 0
            else 0.0
        )

        return BulkImportStatusResponse(
            file_id=file_record.id,
            file_name=file_record.file_name,
            status=job.status,
            total_rows=total_rows,
            processed_rows=processed_rows,
            success_count=success_count,
            error_count=error_count,
            inprogress_count=max(0, total_rows - processed_rows),
            new_count=0,
            progress_percent=progress_percent,
        )
    def list_bulk_import_assets(
        self,
        file_id: UUID,
        current_user: User,
    ) -> BulkImportDetailsResponse:
        file_record = self.repository.get_import_file(file_id)

        if file_record is None:
            raise AssetNotFoundException(
                f"Bulk-import file '{file_id}' was not found."
            )

        rows = self.repository.list_by_import_file(file_id)
        counts = self.repository.get_import_counts(file_id)

        total_rows = sum(counts.values())
        if counts["INPROGRESS"] > 0 or counts["NEW"] > 0:
            overall_status = "INPROGRESS"
        elif total_rows > 0 and counts["ERROR"] == 0:
            overall_status = "SUCCESS"
        elif total_rows > 0 and counts["SUCCESS"] > 0:
            overall_status = "COMPLETED_WITH_ERRORS"
        else:
            overall_status = "FAILED"

        assets = [
            BulkImportAssetItem(
                row_number=index,
                asset_id=asset.id,
                upload_status=asset.upload_status or "NEW",
                error=asset.error,
                tag=asset.code,
                name=asset.name,
                type=asset.asset_type,
                site_id=asset.site_id,
                area=asset.area,
                manufacturer=asset.manufacturer,
                model=asset.model,
                commissioned_on=asset.commissioned_date,
                rating_kva=asset.rating,
                criticality=asset.criticality,
                voltage=asset.voltage,
                current=asset.current,
                load_percent=asset.load,
            )
            for index, asset in enumerate(rows, start=1)
        ]

        return BulkImportDetailsResponse(
            file_id=file_id,
            file_name=file_record.file_name,
            status=overall_status,
            total_rows=total_rows,
            success_count=counts["SUCCESS"],
            error_count=counts["ERROR"],
            inprogress_count=counts["INPROGRESS"],
            assets=assets,
        )

import logging
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID

logger = logging.getLogger(__name__)


def process_asset_bulk_import_background(file_id: UUID) -> None:
    import logging
    import math

    logger = logging.getLogger(__name__)
    db = SessionLocal()
    service = None

    total_rows = 0
    processed_rows = 0
    success_count = 0
    error_count = 0

    def update_job(status: str, finished: bool = False) -> None:
        """Persist the current import progress and job status."""
        try:
            job = service.bulk_import_job_repository.get_by_id(file_id)

            if job is None:
                logger.error("Import job not found: %s", file_id)
                return

            job.status = status
            job.total_rows = total_rows
            job.processed_rows = processed_rows
            job.success_count = success_count
            job.error_count = error_count

            if finished:
                job.finished_at = utc_now()

            db.commit()

        except Exception:
            db.rollback()
            logger.exception(
                "Failed to update import job: file_id=%s",
                file_id,
            )

    def clean_text(value, default=None):
        if value is None:
            return default

        if isinstance(value, float) and math.isnan(value):
            return default

        value = str(value).strip()

        if not value or value.lower() in {"nan", "none", "null"}:
            return default

        return value

    def insert_error_asset(
        site_id,
        name,
        code,
        asset_type,
        row_number,
        error_message,
    ) -> bool:
        """Insert an ERROR row into the assets table."""
        try:
            error_asset = Asset(
                site_id=site_id,
                name=(name or f"Invalid Asset {row_number}")[:150],
                code=(code or f"ERR-ROW-{row_number}")[:100],
                asset_type=(asset_type or "Unknown")[:100],
                file_id=file_id,
                upload_status="ERROR",
                error=str(error_message)[:60000],
                is_deleted=False,
                deleted_at=None,
                created_at=utc_now(),
                updated_at=utc_now(),
            )

            # INSERT ERROR RECORD INTO assets
            db.add(error_asset)
            db.commit()

            logger.info(
                "ERROR asset inserted: file_id=%s row=%s code=%s",
                file_id,
                row_number,
                error_asset.code,
            )
            return True

        except Exception:
            db.rollback()
            logger.exception(
                "Failed to insert ERROR asset: file_id=%s row=%s",
                file_id,
                row_number,
            )
            return False

    try:
        service = AssetService(db)

        # 1. Retrieve the uploaded file.
        file_record = service.repository.get_import_file(file_id)

        if file_record is None:
            logger.error("Import file not found: %s", file_id)
            return

        # 2. Do not process a file that has not passed malware scanning.
        if getattr(file_record, "scan_status", None) != "CLEAN":
            logger.error(
                "Import blocked: file_id=%s scan_status=%s",
                file_id,
                getattr(file_record, "scan_status", None),
            )
            update_job("FAILED", finished=True)
            return

        # 3. Download the file from MinIO.
        file_data = service.minio_service.download_file(
            file_record.storage_path
        )

        extension = Path(file_record.file_name).suffix.lower()

        # 4. Parse CSV or XLSX.
        if extension == ".csv":
            rows, parse_errors = service._parse_csv(file_data)
        elif extension == ".xlsx":
            rows, parse_errors = service._parse_xlsx(file_data)
        else:
            logger.error(
                "Unsupported file extension: %s",
                extension,
            )
            update_job("FAILED", finished=True)
            return

        if parse_errors:
            logger.error(
                "Parsing failed for file_id=%s: %s",
                file_id,
                parse_errors,
            )
            update_job("FAILED", finished=True)
            return

        total_rows = len(rows)

        # 5. Update the job before processing rows.
        update_job("INPROGRESS")

        # 6. Validate rows and resolve valid site codes.
        resolved_site_ids: dict[int, UUID] = {}

        validation_errors = service._validate_import_rows(
            rows,
            resolved_site_ids,
        )

        row_errors: dict[int, list[str]] = {}

        for validation_error in validation_errors:
            row_errors.setdefault(
                validation_error.row, []
            ).append(
                f"{validation_error.field}: "
                f"{validation_error.message}"
            )

        # 7. Process every row independently.
        for row in rows:
            row_number = row["_row_number"]
            site_id = resolved_site_ids.get(row_number)

            code = (
                clean_text(row.get("tag"))
                or f"ERR-ROW-{row_number}"
            )[:100]

            name = (
                clean_text(row.get("name"))
                or f"Invalid Asset {row_number}"
            )[:150]

            asset_type = (
                clean_text(row.get("type")) or "Unknown"
            )[:100]

            # 8. Invalid row: insert an ERROR record into assets.
            if row_number in row_errors:
                error_message = "; ".join(row_errors[row_number])

                if insert_error_asset(
                    site_id=site_id,
                    name=name,
                    code=code,
                    asset_type=asset_type,
                    row_number=row_number,
                    error_message=error_message,
                ):
                    error_count += 1

                processed_rows += 1
                update_job("INPROGRESS")
                continue

            # 9. Valid row: prepare and insert the asset.
            try:
                commissioned_on = row.get("commissioned_on")

                if isinstance(commissioned_on, datetime):
                    commissioned_on = commissioned_on.date()
                elif isinstance(commissioned_on, date):
                    pass
                elif (
                    isinstance(commissioned_on, str)
                    and commissioned_on.strip()
                ):
                    commissioned_on = date.fromisoformat(
                        commissioned_on.strip()
                    )
                else:
                    commissioned_on = None

                raw_load = row.get("load_percent")
                load_value = None

                if clean_text(raw_load) is not None:
                    load_value = int(float(raw_load))

                if load_value is not None and not 0 <= load_value <= 100:
                    raise ValueError(
                        "load_percent must be between 0 and 100"
                    )

                asset = Asset(
                    site_id=site_id,
                    name=name,
                    code=code,
                    asset_type=asset_type,
                    description=clean_text(row.get("description")),
                    area=clean_text(row.get("area")),
                    manufacturer=clean_text(row.get("manufacturer")),
                    model=clean_text(row.get("model")),
                    commissioned_date=commissioned_on,
                    rating=clean_text(row.get("rating_kva")),
                    criticality=clean_text(row.get("criticality")),
                    voltage=clean_text(row.get("voltage")),
                    current=clean_text(row.get("current")),
                    load=load_value,
                    timezone="UTC",
                    file_id=file_id,
                    upload_status="SUCCESS",
                    error=None,
                    is_deleted=False,
                    deleted_at=None,
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )

                # INSERT SUCCESS RECORD INTO assets.
                db.add(asset)
                db.commit()

                success_count += 1

                logger.info(
                    "SUCCESS asset inserted: file_id=%s row=%s code=%s",
                    file_id,
                    row_number,
                    code,
                )

            except Exception as insert_error:
                db.rollback()

                logger.exception(
                    "Asset insertion failed: file_id=%s row=%s",
                    file_id,
                    row_number,
                )

                # Attempt to preserve the failed row as an ERROR record.
                error_message = (
                    "Database constraint failed while inserting asset."
                    if insert_error.__class__.__name__ == "IntegrityError"
                    else str(insert_error)[:2000]
                )

                if insert_error.__class__.__name__ == "IntegrityError":
                    error_message += (
                        " Check for duplicate site/code or invalid references."
                    )

                if insert_error.__class__.__name__ == "IntegrityError":
                    logger.error(
                        "Integrity error for row %s; "
                        "attempting ERROR record insertion",
                        row_number,
                    )

                if insert_error is not None:
                    if insert_error.__class__.__name__ == "IntegrityError":
                        logger.error(
                            "Database constraint error for row %s",
                            row_number,
                        )

                if insert_error is not None:
                    if insert_error.__class__.__name__ == "IntegrityError":
                        # The detailed exception is available in the log.
                        error_message = (
                            f"Database constraint failed for row {row_number}."
                        )

                if insert_error is not None:
                    if insert_error.__class__.__name__ != "IntegrityError":
                        error_message = str(insert_error)[:2000]

                if insert_error is not None:
                    if insert_error.__class__.__name__ == "IntegrityError":
                        logger.error(
                            "Could not insert normal asset row %s",
                            row_number,
                        )

                if insert_error is not None:
                    if insert_error.__class__.__name__ == "IntegrityError":
                        pass

                if insert_error is not None:
                    if insert_error.__class__.__name__ == "IntegrityError":
                        # Do not expose SQL or internal database details.
                        error_message = (
                            f"Asset could not be inserted because of a "
                            f"database constraint violation (row {row_number})."
                        )

                if insert_error is not None:
                    saved = insert_error_asset(
                        site_id=site_id,
                        name=name,
                        code=code,
                        asset_type=asset_type,
                        row_number=row_number,
                        error_message=error_message,
                    )

                    if saved:
                        error_count += 1

            processed_rows += 1
            update_job("INPROGRESS")

        # 10. Persist final job status and counters.
        if error_count > 0 and success_count == 0:
            final_status = "FAILED"
        elif error_count > 0:
            final_status = "COMPLETED_WITH_ERRORS"
        else:
            final_status = "SUCCESS"

        update_job(final_status, finished=True)

        logger.info(
            "Asset import completed: file_id=%s total=%s processed=%s "
            "success=%s errors=%s status=%s",
            file_id,
            total_rows,
            processed_rows,
            success_count,
            error_count,
            final_status,
        )

    except Exception:
        db.rollback()
        logger.exception(
            "Background asset import crashed: file_id=%s",
            file_id,
        )

        if service is not None:
            update_job("FAILED", finished=True)

    finally:
        db.close()

