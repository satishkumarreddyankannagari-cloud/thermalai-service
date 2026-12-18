
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class FileUploadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_type: str
    parent_id: UUID | None
    purpose: str
    file_name: str
    mime_type: str | None
    file_size: int
    bucket_name: str
    storage_path: str
    storage_url: str
    uploaded_by: UUID
    created_at: datetime
    updated_at: datetime
    is_deleted: bool
    deleted_at: datetime | None


class CommonUploadResult(BaseModel):
    success: bool
    message: str
    file: FileUploadResponse | None = None
    workflow_result: dict | None = None
