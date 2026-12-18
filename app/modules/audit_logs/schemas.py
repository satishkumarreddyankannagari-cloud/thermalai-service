from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class AuditLogResponse(BaseModel):
    id: UUID
    timestamp: datetime
    message: str
    user_name: str | None
    operation: str
    module: str
    entity_type: str
    entity_id: UUID | None
    previous_value: dict | list | None = None
    latest_value: dict | list | None = None
    changes: dict | list | None = None


class AuditLogListResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[AuditLogResponse]