
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.users.models import User

from app.modules.report_access_logs.service import (
    ReportAccessLogService,
)
from app.modules.report_access_logs.schemas import (
    ReportAccessLogListResponse,
)


router = APIRouter(
    prefix="/api/report-access-logs",
    tags=["Report Access Logs"],
)


@router.get(
    "",
    response_model=ReportAccessLogListResponse,
    summary="Get report access audit history",
)
def get_report_access_logs(
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=200),

    ticket_id: UUID | None = Query(None),
    inspection_id: UUID | None = Query(None),
    user_id: UUID | None = Query(None),

    action: str | None = Query(None),
    version_number: int | None = Query(None, ge=1),

    start_date: datetime | None = Query(None),
    end_date: datetime | None = Query(None),

    search: str | None = Query(None, max_length=200),

    current_user: User = Depends(
        require_permission("VIEW_AUDIT_LOGS")
    ),
    db: Session = Depends(get_db),
):
    return ReportAccessLogService(db).get_access_logs(
        current_user=current_user,
        offset=offset,
        limit=limit,
        ticket_id=ticket_id,
        inspection_id=inspection_id,
        user_id=user_id,
        action=action,
        version_number=version_number,
        start_date=start_date,
        end_date=end_date,
        search=search,
    )
