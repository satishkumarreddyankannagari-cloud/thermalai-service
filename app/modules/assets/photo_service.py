import hashlib
import logging
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.common.file_constants import FileParentType, FilePurpose
from app.common.minio_service import MinIOService
from app.common.utils import utc_now
from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.assets.models import Asset
from app.modules.assets.schemas import AssetPhotoResponse
from app.modules.assets.service import AssetService
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.files.file_metadata_service import FileMetadataService
from app.modules.files.models import FileMaster
from app.modules.site_layouts.service import detect_image_content_type
from app.modules.users.models import User

logger = logging.getLogger(__name__)

AUDIT_MODULE = "ASSET_MANAGEMENT"
AUDIT_ENTITY = "ASSET"
CLEAN_SCAN_STATUS = "CLEAN"
PHOTO_NOT_FOUND = "Photo not found."

# (file name, declared content type, raw bytes) as read by the router.
PhotoUpload = tuple[str, str | None, bytes]


class AssetPhotoService:
    """Registration photos of an asset, stored in file_master and MinIO."""

    def __init__(self, db: Session):
        self.db = db
        self.asset_service = AssetService(db)
        self.minio = MinIOService()
        self.audit_service = ApplicationLogService(db)

    # Public API

    def upload_photos(
        self,
        site_id: UUID,
        asset_id: UUID,
        files: list[PhotoUpload],
        current_user: User,
    ) -> list[AssetPhotoResponse]:
        asset = self._get_asset(site_id, asset_id, current_user)
        if not asset.is_active:
            raise AppException(
                "Inactive assets cannot receive photos.", status_code=422
            )
        if not files:
            raise AppException("Select at least one photo to upload.", status_code=422)
        self._check_photo_limit(asset.id, len(files))

        # Validate every file before storing anything.
        validated = [
            self._validate(name, content_type, content)
            for name, content_type, content in files
        ]

        uploaded_paths: list[str] = []
        try:
            records = [
                self._store(asset.id, item, current_user, uploaded_paths)
                for item in validated
            ]
            self._audit(
                asset,
                OperationType.UPDATE,
                f"{len(records)} photo(s) added to asset {asset.name}",
                current_user,
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            self._remove_objects(uploaded_paths)
            raise

        return [self._to_response(site_id, asset.id, record) for record in records]

    def list_photos(
        self,
        site_id: UUID,
        asset_id: UUID,
        current_user: User,
    ) -> list[AssetPhotoResponse]:
        asset = self._get_asset(site_id, asset_id, current_user)
        statement = self._active_photos(asset.id).order_by(FileMaster.created_at.asc())
        records = list(self.db.scalars(statement).all())
        if not records:
            return []

        # Chosen cover first; without one, the oldest photo is the cover.
        cover = next(
            (r for r in records if r.purpose == FilePurpose.ASSET_PHOTO_COVER.value),
            records[0],
        )
        ordered = [cover, *(r for r in records if r is not cover)]
        return [
            self._to_response(site_id, asset.id, record, is_cover=record is cover)
            for record in ordered
        ]

    def get_photo_content(
        self,
        site_id: UUID,
        asset_id: UUID,
        photo_id: UUID,
        current_user: User,
    ) -> tuple[bytes, str, str]:
        asset = self._get_asset(site_id, asset_id, current_user)
        photo = self._get_photo(asset.id, photo_id)
        try:
            content = self.minio.download_file(photo.storage_path)
        except Exception as exc:
            logger.exception("Failed to retrieve asset photo %s", photo_id)
            raise AppException(
                "Unable to retrieve the photo.", status_code=502
            ) from exc
        return content, photo.mime_type or "application/octet-stream", photo.file_name

    def delete_photo(
        self,
        site_id: UUID,
        asset_id: UUID,
        photo_id: UUID,
        current_user: User,
    ) -> None:
        asset = self._get_asset(site_id, asset_id, current_user)
        photo = self._get_photo(asset.id, photo_id)
        now = utc_now()
        photo.is_deleted = True
        photo.deleted_at = now
        photo.updated_at = now
        self._audit(
            asset,
            OperationType.DELETE,
            f"Photo {photo.file_name} deleted from asset {asset.name}",
            current_user,
        )
        self.db.commit()

    def set_cover(
        self,
        site_id: UUID,
        asset_id: UUID,
        photo_id: UUID,
        current_user: User,
    ) -> None:
        asset = self._get_asset(site_id, asset_id, current_user)
        if not asset.is_active:
            raise AppException(
                "Inactive assets cannot change their cover photo.", status_code=422
            )
        photo = self._get_photo(asset.id, photo_id)
        now = utc_now()
        # One cover per asset: the previous cover goes back to a normal photo.
        previous = self.db.scalars(
            self._active_photos(asset.id).where(
                FileMaster.purpose == FilePurpose.ASSET_PHOTO_COVER.value,
                FileMaster.id != photo.id,
            )
        ).all()
        for record in previous:
            record.purpose = FilePurpose.ASSET_PHOTO.value
            record.updated_at = now
        photo.purpose = FilePurpose.ASSET_PHOTO_COVER.value
        photo.updated_at = now
        self._audit(
            asset,
            OperationType.UPDATE,
            f"Photo {photo.file_name} set as cover of asset {asset.name}",
            current_user,
        )
        self.db.commit()

    # Helpers

    def _get_asset(self, site_id: UUID, asset_id: UUID, current_user: User) -> Asset:
        # current_user is required: _validate_site skips the scope check without it.
        self.asset_service._validate_site(site_id, current_user=current_user)
        return self.asset_service._get_owned_asset(site_id, asset_id)

    @staticmethod
    def _active_photos(asset_id: UUID) -> Select:
        return select(FileMaster).where(
            FileMaster.parent_type == FileParentType.ASSET_PHOTOS.value,
            FileMaster.parent_id == asset_id,
            FileMaster.is_deleted.is_(False),
            FileMaster.scan_status == CLEAN_SCAN_STATUS,
        )

    def _get_photo(self, asset_id: UUID, photo_id: UUID) -> FileMaster:
        # Filtering by asset_id stops reading another asset's photo by its id.
        photo = self.db.scalar(
            self._active_photos(asset_id).where(FileMaster.id == photo_id)
        )
        if photo is None:
            raise AppException(PHOTO_NOT_FOUND, status_code=404)
        return photo

    def _check_photo_limit(self, asset_id: UUID, new_count: int) -> None:
        self.db.execute(
            select(Asset.id).where(Asset.id == asset_id).with_for_update()
        )
        existing = (
            self.db.scalar(
                select(func.count()).select_from(
                    self._active_photos(asset_id).subquery()
                )
            )
            or 0
        )
        if existing + new_count > settings.MAX_ASSET_PHOTOS:
            raise AppException(
                f"An asset can have at most {settings.MAX_ASSET_PHOTOS} photos "
                f"({existing} already uploaded).",
                status_code=422,
            )

    @staticmethod
    def _validate(
        file_name: str, content_type: str | None, content: bytes
    ) -> tuple[str, str, bytes]:
        safe_name = Path(file_name.replace("\\", "/")).name
        if not safe_name:
            raise AppException("A valid image filename is required.", status_code=400)
        # Size, extension and declared type are checked by the ASSET_PHOTO
        # upload policy in the router; here we only read the real image type.
        actual_type = detect_image_content_type(content)
        if actual_type is None:
            raise AppException(
                "Unsupported image. Upload a valid JPG, PNG, or WEBP image.",
                status_code=415,
            )
        return safe_name, actual_type, content

    def _store(
        self,
        asset_id: UUID,
        item: tuple[str, str, bytes],
        current_user: User,
        uploaded_paths: list[str],
    ) -> FileMaster:
        safe_name, actual_type, content = item
        storage_path = f"asset_photos/{asset_id}/{uuid4()}_{safe_name}"
        self.minio.upload_file(storage_path, content, actual_type)
        uploaded_paths.append(storage_path)
        return FileMetadataService.record_upload(
            self.db,
            parent_type=FileParentType.ASSET_PHOTOS,
            parent_id=asset_id,
            purpose=FilePurpose.ASSET_PHOTO.value,
            file_name=safe_name,
            mime_type=actual_type,
            file_size=len(content),
            storage_path=storage_path,
            uploaded_by=current_user.id,
            scan_status=CLEAN_SCAN_STATUS,
            scan_sha256=hashlib.sha256(content).hexdigest(),
        )

    def _remove_objects(self, paths: list[str]) -> None:
        for path in paths:
            try:
                self.minio.delete_file(path)
            except Exception:
                logger.exception("Could not remove orphaned asset photo: %s", path)

    def _audit(
        self,
        asset: Asset,
        operation: OperationType,
        message: str,
        current_user: User,
    ) -> None:
        self.audit_service.save_log(
            message=message,
            user_name=current_user.email,
            operation=operation,
            module=AUDIT_MODULE,
            entity_type=AUDIT_ENTITY,
            entity_id=asset.id,
            previous_value=None,
            latest_value=None,
            changes=None,
        )

    @staticmethod
    def _to_response(
        site_id: UUID, asset_id: UUID, record: FileMaster, *, is_cover: bool = False
    ) -> AssetPhotoResponse:
        return AssetPhotoResponse(
            is_cover=is_cover,
            id=record.id,
            file_name=record.file_name,
            mime_type=record.mime_type,
            file_size=record.file_size,
            uploaded_by=record.uploaded_by,
            uploaded_at=record.created_at,
            content_url=f"/api/sites/{site_id}/assets/{asset_id}/photos/{record.id}/content",
        )
