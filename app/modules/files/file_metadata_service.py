from datetime import datetime
from pathlib import Path
from uuid import UUID
from urllib.parse import quote
from sqlalchemy.orm import Session

from app.common.file_constants import FileParentType
from app.common.utils import generate_uuid, utc_now
from app.core.config import settings
from app.modules.files.models import FileMaster


class FileMetadataService:

    @staticmethod
    def build_storage_url(storage_path: str) -> str:
        endpoint = settings.MINIO_ENDPOINT.rstrip("/")
        bucket = quote(settings.MINIO_BUCKET_NAME, safe="")
        path = quote(storage_path, safe="/")

        if endpoint.startswith(("http://", "https://")):
            base_url = endpoint
        else:
            scheme = "https" if settings.MINIO_SECURE else "http"
            base_url = f"{scheme}://{endpoint}"

        return f"{base_url}/{bucket}/{path}"

    @staticmethod
    def record_upload(
        db: Session,
        *,
        parent_type: FileParentType,
        parent_id: UUID | None,
        purpose: str,
        file_name: str,
        mime_type: str | None,
        file_size: int,
        storage_path: str,
        uploaded_by: UUID,
        file_id: UUID | None = None,
        scan_status: str = "CLEAN",
        scan_sha256: str | None = None,
    ) -> FileMaster:
        now = utc_now()

        record = FileMaster(
            id=file_id or generate_uuid(),
            parent_type=(
                parent_type.value
                if hasattr(parent_type, "value")
                else parent_type
            ),
            parent_id=parent_id,
            purpose=purpose,
            file_name=Path(file_name).name[:255],
            mime_type=(mime_type or "application/octet-stream")[:150],
            file_size=file_size,
            bucket_name=settings.MINIO_BUCKET_NAME,
            storage_path=storage_path,
            storage_url=FileMetadataService.build_storage_url(storage_path),
            scan_status=scan_status,
            scan_sha256=scan_sha256,
            scan_completed_at=now if scan_status == "CLEAN" else None,
            uploaded_by=uploaded_by,
            created_at=now,
            updated_at=now,
            is_deleted=False,
            deleted_at=None,
        )

        db.add(record)
        return record