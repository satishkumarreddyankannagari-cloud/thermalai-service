
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ReportAccessLogResponse(BaseModel):
    id: UUID

    ticket_id: UUID
    ticket_number: str
    ticket_title: str

    inspection_id: UUID
    inspection_number: str
    asset_name: str

    report_version_id: UUID | None = None
    version_number: int | None = None
    report_status: str

    user_id: UUID
    user_name: str
    user_email: str
    user_role: str

    action: str
    accessed_at: datetime

    ip_address: str | None = None
    user_agent: str | None = None


class ReportAccessLogListResponse(BaseModel):
    total: int
    views: int
    previews: int
    downloads: int
    offset: int
    limit: int
    items: list[ReportAccessLogResponse]
