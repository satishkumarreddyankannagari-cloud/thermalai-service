import hashlib
import json
import logging
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.common.file_constants import FileParentType, FilePurpose
from app.common.minio_service import MinIOService
from app.common.utils import generate_uuid, utc_now
from app.modules.upload_policies.service import validate_upload_bytes
from app.core.exceptions import AppException
from app.modules.assets.repository import AssetRepository
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import calculate_changes, model_to_audit_dict
from app.modules.files.file_metadata_service import FileMetadataService
from app.modules.site_layouts.models import SiteLayout, SiteLayoutAssetPin
from app.modules.site_layouts.repository import SiteLayoutRepository
from app.modules.site_layouts.severity_resolver import AssetSeverityResolver
from app.modules.sites.repository import SiteRepository
from app.modules.users.models import User

logger = logging.getLogger(__name__)

MODULE_NAME = "SITE_LAYOUT_MANAGEMENT"
LAYOUT_ENTITY = "SITE_LAYOUT"
PIN_ENTITY = "SITE_LAYOUT_ASSET_PIN"

def detect_image_content_type(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class SiteLayoutService:
    def __init__(self, db: Session):
        self.db = db
        self.repository = SiteLayoutRepository(db)
        self.site_repository = SiteRepository(db)
        self.asset_repository = AssetRepository(db)
        self.minio = MinIOService()
        self.severity_resolver = AssetSeverityResolver()
        self.audit_service = ApplicationLogService(db)

    def _get_site_and_authorize(self, site_id: UUID, user: User):
        site = self.site_repository.get_by_id(site_id)
        if site is None:
            raise AppException("Site not found.", status_code=404)

        from app.core.access import assert_site_visible

        assert_site_visible(self.db, user, site.client_id, site.id)
        return site

    def _get_layout(self, layout_id: UUID, site_id: UUID | None = None) -> SiteLayout:
        layout = self.repository.get_layout(layout_id, site_id)
        if layout is None:
            raise AppException("Site layout not found.", status_code=404)
        return layout

    @staticmethod
    def _layout_dict(layout: SiteLayout) -> dict:
        return {
            "id": layout.id,
            "site_id": layout.site_id,
            "name": layout.name,
            "layout_type": layout.layout_type,
            "file_id": layout.file_id,
            "image_url": f"/api/sites/{layout.site_id}/layouts/{layout.id}/image",
            "is_active": layout.is_active,
            "created_by": layout.created_by,
            "created_at": layout.created_at,
            "updated_at": layout.updated_at,
        }

    def _validate_image(
        self, file_name: str, declared_type: str | None, content: bytes
    ) -> str:
        if not content:
            raise AppException("Uploaded image is empty.", status_code=400)
        validate_upload_bytes(
            self.db,
            file_name=file_name,
            content_type=declared_type,
            content=content,
            category_key="SITE_LAYOUT",
        )

        actual_type = detect_image_content_type(content)
        if actual_type is None:
            raise AppException(
                "Unsupported image. Upload a valid JPG, PNG, or WEBP image.",
                status_code=415,
            )

        return actual_type

    def create_layout(
        self,
        *,
        site_id: UUID,
        name: str,
        layout_type: str,
        file_name: str,
        content_type: str | None,
        content: bytes,
        current_user: User,
    ) -> dict:
        self._get_site_and_authorize(site_id, current_user)
        safe_name = Path(file_name.replace("\\", "/")).name
        if not safe_name:
            raise AppException("A valid image filename is required.", status_code=400)
        actual_type = self._validate_image(safe_name, content_type, content)
        if layout_type not in {"SITE_MAP", "SLD"}:
            raise AppException("layout_type must be SITE_MAP or SLD.", status_code=422)
        if not name.strip():
            raise AppException("Layout name is required.", status_code=422)

        layout_id = generate_uuid()
        storage_path = f"site_layouts/{site_id}/{layout_id}/{uuid4()}_{safe_name}"
        uploaded = False

        try:
            # Upload first, then create FileMaster before SiteLayout because
            # site_layouts.file_id has a real FK to file_master.id.
            self.minio.upload_file(storage_path, content, actual_type)
            uploaded = True

            file_id = generate_uuid()
            file_record = FileMetadataService.record_upload(
                self.db,
                parent_type=FileParentType.SITE_LAYOUTS,
                parent_id=None,
                purpose=FilePurpose.SITE_LAYOUT_IMAGE.value,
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

            now = utc_now()
            layout = SiteLayout(
                id=layout_id,
                site_id=site_id,
                name=name.strip(),
                layout_type=layout_type,
                file_id=file_record.id,
                is_active=True,
                is_deleted=False,
                created_by=current_user.id,
                created_at=now,
                updated_at=now,
            )
            self.db.add(layout)
            self.db.flush()

            # FileMaster uses a polymorphic parent reference (no FK).
            file_record.parent_id = layout.id
            file_record.updated_at = now

            # Capture the newly created layout and stage its audit entry.
            latest_value = model_to_audit_dict(layout)

            self.audit_service.save_log(
                message=f"Site layout created successfully: {layout.name}",
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module=MODULE_NAME,
                entity_type=LAYOUT_ENTITY,
                entity_id=layout.id,
                previous_value=None,
                latest_value=json.dumps(latest_value, default=str),
                changes=None,
            )

            self.db.commit()
            self.db.refresh(layout)
            return self._layout_dict(layout)
        except Exception:
            self.db.rollback()
            if uploaded:
                try:
                    self.minio.delete_file(storage_path)
                except Exception:
                    logger.exception(
                        "Could not remove orphaned layout image: %s", storage_path
                    )
            raise

    def list_layouts(self, site_id: UUID, current_user: User) -> list[dict]:
        self._get_site_and_authorize(site_id, current_user)
        result = []
        for layout in self.repository.list_layouts(site_id):
            file_record = self.repository.get_file(layout.file_id)
            if file_record is None:
                continue
            result.append(self._layout_dict(layout))
        return result

    def get_layout_detail(
        self, site_id: UUID, layout_id: UUID, current_user: User
    ) -> dict:
        self._get_site_and_authorize(site_id, current_user)
        layout = self._get_layout(layout_id, site_id)
        file_record = self.repository.get_file(layout.file_id)
        if file_record is None:
            raise AppException("Layout image metadata not found.", status_code=404)

        pins = [
            self._pin_dict(pin, asset)
            for pin, asset in self.repository.list_pins(layout.id)
        ]

        response = self._layout_dict(layout)
        response["pins"] = pins
        return response

    def update_layout(
        self,
        site_id: UUID,
        layout_id: UUID,
        name: str | None,
        layout_type: str | None,
        current_user: User,
        file_name: str | None = None,
        content_type: str | None = None,
        content: bytes | None = None,
    ) -> dict:
        self._get_site_and_authorize(site_id, current_user)

        if name is None and layout_type is None and content is None:
            raise AppException(
                "At least one layout field must be supplied.",
                status_code=422,
            )

        layout = self._get_layout(layout_id, site_id)

        # A different layout type is a different drawing,
        # so the old image cannot carry over.
        if (
            layout_type is not None
            and layout_type != layout.layout_type
            and content is None
        ):
            raise AppException(
                "A replacement image is required when changing the layout type.",
                status_code=422,
            )

        old_file = self.repository.get_file(layout.file_id) if layout.file_id else None
        old_storage_path = old_file.storage_path if old_file else None

        # Snapshot for audit "previous_value"
        previous_json = {
            "name": layout.name,
            "layout_type": layout.layout_type,
            "is_active": layout.is_active,
            "file_id": str(layout.file_id) if layout.file_id else None,
        }

        uploaded = False
        new_storage_path: str | None = None
        new_file_record = None

        try:
            # --------------------------------------------------
            # 1. Validate replacement image (if provided)
            # --------------------------------------------------
            if content is not None:
                if not file_name:
                    raise AppException(
                        "A valid image filename is required.",
                        status_code=400,
                    )
                safe_name = Path(file_name.replace("\\", "/")).name
                if not safe_name:
                    raise AppException(
                        "A valid image filename is required.",
                        status_code=400,
                    )
                actual_type = self._validate_image(safe_name, content_type, content)
            else:
                safe_name = None
                actual_type = None

            # --------------------------------------------------
            # 2. Apply metadata changes
            # --------------------------------------------------
            if name is not None:
                cleaned_name = name.strip()
                if not cleaned_name:
                    raise AppException(
                        "Layout name cannot be empty.",
                        status_code=422,
                    )
                layout.name = cleaned_name

            if layout_type is not None:
                if layout_type not in {"SITE_MAP", "SLD"}:
                    raise AppException(
                        "layout_type must be SITE_MAP or SLD.",
                        status_code=422,
                    )
                layout.layout_type = layout_type

            # --------------------------------------------------
            # 3. Upload new image + create new FileMaster
            # --------------------------------------------------
            if content is not None:
                assert safe_name is not None and actual_type is not None

                new_storage_path = (
                    f"site_layouts/{site_id}/{layout.id}/{uuid4()}_{safe_name}"
                )
                self.minio.upload_file(new_storage_path, content, actual_type)
                uploaded = True

                new_file_record = FileMetadataService.record_upload(
                    self.db,
                    parent_type=FileParentType.SITE_LAYOUTS,
                    parent_id=layout.id,
                    purpose=FilePurpose.SITE_LAYOUT_IMAGE.value,
                    file_name=safe_name,
                    mime_type=actual_type,
                    file_size=len(content),
                    storage_path=new_storage_path,
                    uploaded_by=current_user.id,
                    file_id=generate_uuid(),
                    scan_status="CLEAN",
                    scan_sha256=hashlib.sha256(content).hexdigest(),
                )
                self.db.flush()

                layout.file_id = new_file_record.id

            # --------------------------------------------------
            # 4. Persist layout + soft-delete old FileMaster
            # --------------------------------------------------
            now = utc_now()
            layout.updated_at = now

            if old_file is not None and new_file_record is not None:
                old_file.is_deleted = True
                old_file.deleted_at = now
                old_file.updated_at = now

            # Pin coordinates belong to the old image; they are meaningless on a new one
            if new_file_record is not None:
                self._soft_delete_layout_pins(
                    layout,
                    now,
                    current_user,
                    reason=f"layout image replaced on {layout.name}",
                )

            self.repository.update_layout(layout)

            # --------------------------------------------------
            # 5. Audit log
            # --------------------------------------------------
            latest_json = {
                "name": layout.name,
                "layout_type": layout.layout_type,
                "is_active": layout.is_active,
                "file_id": str(layout.file_id) if layout.file_id else None,
            }
            changes = {
                k: {"from": previous_json[k], "to": latest_json[k]}
                for k in latest_json
                if previous_json.get(k) != latest_json.get(k)
            }

            self.audit_service.save_log(
                message=f"Site layout updated successfully: {layout.name}",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module=MODULE_NAME,
                entity_type=LAYOUT_ENTITY,
                entity_id=layout.id,
                previous_value=json.dumps(previous_json, default=str),
                latest_value=json.dumps(latest_json, default=str),
                changes=changes or None,
            )

            # --------------------------------------------------
            # 6. Commit
            # --------------------------------------------------
            self.db.commit()
            self.db.refresh(layout)

        except Exception:
            self.db.rollback()
            if uploaded and new_storage_path:
                try:
                    self.minio.delete_file(new_storage_path)
                except Exception:
                    logger.exception(
                        "Could not remove replacement layout image: %s",
                        new_storage_path,
                    )
            raise

        # --------------------------------------------------
        # 7. Remove old MinIO object AFTER successful commit
        # --------------------------------------------------
        # Keep the current image when this was a metadata-only update.
        # The previous object is obsolete only after a replacement file has
        # been attached to the layout and the database transaction committed.
        if old_storage_path and new_file_record is not None:
            try:
                self.minio.delete_file(old_storage_path)
            except Exception:
                logger.exception(
                    "Could not remove previous layout image: %s",
                    old_storage_path,
                )

        return self._layout_dict(layout)

    def _soft_delete_layout_pins(
        self, layout: SiteLayout, now, current_user: User, reason: str
    ) -> None:
        """Soft-delete and audit every active pin on the layout. Caller commits."""
        active_pins = self.repository.list_active_pins_for_layout(layout.id)
        previous_values = {pin.id: model_to_audit_dict(pin) for pin in active_pins}

        for pin in active_pins:
            pin.is_deleted = True
            pin.deleted_at = now
            pin.updated_at = now
        self.db.flush()

        # Each pin is independently audited.
        for pin in active_pins:
            previous_json = json.dumps(previous_values[pin.id], default=str)
            latest_json = json.dumps(model_to_audit_dict(pin), default=str)
            self.audit_service.save_log(
                message=f"Asset pin deleted successfully: {pin.id} ({reason})",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module=MODULE_NAME,
                entity_type=PIN_ENTITY,
                entity_id=pin.id,
                previous_value=previous_json,
                latest_value=latest_json,
                changes=calculate_changes(previous_json, latest_json),
            )

    def delete_layout(self, site_id: UUID, layout_id: UUID, current_user: User) -> dict:
        self._get_site_and_authorize(site_id, current_user)
        layout = self._get_layout(layout_id, site_id)
        now = utc_now()

        # Capture original values before soft-deleting the layout.
        layout_previous = model_to_audit_dict(layout)

        try:
            layout.is_deleted = True
            layout.is_active = False
            layout.deleted_at = now
            layout.updated_at = now

            file_record = self.repository.get_file(layout.file_id)
            if file_record:
                file_record.is_deleted = True
                file_record.deleted_at = now
                file_record.updated_at = now

            self.db.flush()

            # Capture the soft-deleted state and calculate field-level changes,
            # matching the audit pattern used by the Sites module.
            layout_latest = model_to_audit_dict(layout)
            layout_previous_json = json.dumps(layout_previous, default=str)
            layout_latest_json = json.dumps(layout_latest, default=str)
            layout_changes = calculate_changes(
                layout_previous_json,
                layout_latest_json,
            )

            self.audit_service.save_log(
                message=f"Site layout deleted successfully: {layout.name}",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module=MODULE_NAME,
                entity_type=LAYOUT_ENTITY,
                entity_id=layout.id,
                previous_value=layout_previous_json,
                latest_value=layout_latest_json,
                changes=layout_changes,
            )

            self._soft_delete_layout_pins(
                layout,
                now,
                current_user,
                reason=f"site layout {layout.name} deleted",
            )

            # One commit persists the layout, pins, file metadata and audit logs.
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

        return {"message": "Site layout deleted successfully."}

    def get_layout_image(
        self,
        site_id: UUID,
        layout_id: UUID,
        current_user: User,
    ) -> tuple[bytes, str, str]:
        self._get_site_and_authorize(site_id, current_user)
        layout = self._get_layout(layout_id, site_id)
        file_record = self.repository.get_file(layout.file_id)
        if file_record is None or file_record.scan_status != "CLEAN":
            raise AppException("Layout image is unavailable.", status_code=404)
        try:
            content = self.minio.download_file(file_record.storage_path)
        except Exception as exc:
            logger.exception("Failed to retrieve site layout image %s", layout_id)
            raise AppException(
                "Unable to retrieve layout image.", status_code=502
            ) from exc
        return (
            content,
            file_record.mime_type or "application/octet-stream",
            file_record.file_name,
        )

    def _validate_asset_for_layout(self, layout: SiteLayout, asset_id: UUID):
        asset = self.asset_repository.get_by_id(asset_id)
        if asset is None or asset.site_id != layout.site_id:
            raise AppException(
                "Selected asset does not exist or does not belong to this site.",
                status_code=404,
            )
        return asset

    def create_pin(
        self,
        site_id: UUID,
        layout_id: UUID,
        payload: dict,
        current_user: User,
    ) -> dict:
        self._get_site_and_authorize(site_id, current_user)
        layout = self._get_layout(layout_id, site_id)
        asset = self._validate_asset_for_layout(layout, payload["asset_id"])
        if self.repository.get_active_pin_for_asset(layout.id, asset.id):
            raise AppException(
                "This asset is already pinned on this layout.",
                status_code=409,
            )
        now = utc_now()
        pin = SiteLayoutAssetPin(
            id=generate_uuid(),
            layout_id=layout.id,
            asset_id=asset.id,
            x_position=payload["x_position"],
            y_position=payload["y_position"],
            is_deleted=False,
            created_at=now,
            updated_at=now,
        )
        try:
            self.repository.create_pin(pin)
            self.db.flush()
            latest_value = model_to_audit_dict(pin)

            self.audit_service.save_log(
                message=(
                    f"Asset pin created successfully for {asset.name} "
                    f"on layout {layout.name}"
                ),
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module=MODULE_NAME,
                entity_type=PIN_ENTITY,
                entity_id=pin.id,
                previous_value=None,
                latest_value=json.dumps(latest_value, default=str),
                changes=None,
            )
            self.db.commit()
            self.db.refresh(pin)
        except Exception:
            self.db.rollback()
            raise
        return self._pin_dict(pin, asset)

    def _pin_dict(self, pin: SiteLayoutAssetPin, asset) -> dict:
        severity_data = self.severity_resolver.get_latest_severity(asset.id)
        return {
            "id": pin.id,
            "layout_id": pin.layout_id,
            "asset_id": pin.asset_id,
            "asset_name": asset.name,
            "asset_code": asset.code,
            "asset_type": asset.asset_type,
            "asset_area": asset.area,
            "asset_manufacturer": asset.manufacturer,
            "asset_model": asset.model,
            "asset_criticality": asset.criticality,
            "asset_condition": asset.condition,
            "asset_health_score": asset.health_score,
            "asset_last_inspection": asset.last_inspection,
            "x_position": float(pin.x_position),
            "y_position": float(pin.y_position),
            "severity": severity_data["severity"],
            "severity_updated_at": severity_data["severity_updated_at"],
            "created_at": pin.created_at,
            "updated_at": pin.updated_at,
        }

    def update_pin(
        self,
        site_id: UUID,
        layout_id: UUID,
        pin_id: UUID,
        payload: dict,
        current_user: User,
    ) -> dict:
        self._get_site_and_authorize(site_id, current_user)
        layout = self._get_layout(layout_id, site_id)
        pin = self.repository.get_pin(pin_id, layout.id)
        if pin is None:
            raise AppException("Asset pin not found.", status_code=404)

        # Capture the original pin before changing asset or coordinates.
        previous_value = model_to_audit_dict(pin)

        try:
            if "asset_id" in payload:
                asset = self._validate_asset_for_layout(layout, payload["asset_id"])
                existing = self.repository.get_active_pin_for_asset(layout.id, asset.id)
                if existing is not None and existing.id != pin.id:
                    raise AppException(
                        "This asset is already pinned on this layout.",
                        status_code=409,
                    )
                pin.asset_id = asset.id
            else:
                asset = self._validate_asset_for_layout(layout, pin.asset_id)

            if "x_position" in payload:
                pin.x_position = payload["x_position"]
            if "y_position" in payload:
                pin.y_position = payload["y_position"]
            pin.updated_at = utc_now()

            self.repository.update_pin(pin)
            self.db.flush()

            latest_value = model_to_audit_dict(pin)
            previous_json = json.dumps(previous_value, default=str)
            latest_json = json.dumps(latest_value, default=str)
            changes = calculate_changes(previous_json, latest_json)

            if not changes:
                self.db.rollback()
                return self._pin_dict(pin, asset)

            self.audit_service.save_log(
                message=(
                    f"Asset pin updated successfully: {pin.id} on layout {layout.name}"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module=MODULE_NAME,
                entity_type=PIN_ENTITY,
                entity_id=pin.id,
                previous_value=previous_json,
                latest_value=latest_json,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(pin)
        except Exception:
            self.db.rollback()
            raise

        return self._pin_dict(pin, asset)

    def delete_pin(
        self,
        site_id: UUID,
        layout_id: UUID,
        pin_id: UUID,
        current_user: User,
    ) -> dict:
        self._get_site_and_authorize(site_id, current_user)
        layout = self._get_layout(layout_id, site_id)
        pin = self.repository.get_pin(pin_id, layout.id)
        if pin is None:
            raise AppException("Asset pin not found.", status_code=404)

        previous_value = model_to_audit_dict(pin)
        now = utc_now()

        try:
            pin.is_deleted = True
            pin.deleted_at = now
            pin.updated_at = now

            self.db.flush()
            latest_value = model_to_audit_dict(pin)
            previous_json = json.dumps(previous_value, default=str)
            latest_json = json.dumps(latest_value, default=str)
            changes = calculate_changes(previous_json, latest_json)

            self.audit_service.save_log(
                message=f"""Asset pin deleted successfully:
                    {pin.id} from layout {layout.name}""",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module=MODULE_NAME,
                entity_type=PIN_ENTITY,
                entity_id=pin.id,
                previous_value=previous_json,
                latest_value=latest_json,
                changes=changes,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

        return {"message": "Asset pin deleted successfully."}
