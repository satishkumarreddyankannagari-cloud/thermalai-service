from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.modules.users.models import User
from app.core.dependencies import require_permission
from app.modules.audit_logs.schemas import AuditLogListResponse
from app.modules.audit_logs.service import ApplicationLogService


router = APIRouter(
    prefix="/audit-logs",
    tags=["Audit-Logs"],
)


@router.get(
    "/all",
    response_model=AuditLogListResponse,
    dependencies=[Depends(require_permission("AUDIT_LOGS_ALL_LIST_VIEW"))],
)
def get_all_audit_logs(
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    module: str | None = Query(default=None),
    entity_type: str | None = Query(default=None),
    entity_id: UUID | None = Query(default=None),
    operation: str | None = Query(default=None),
    user_name: str | None = Query(default=None),
    start_date: datetime | None = Query(default=None),
    end_date: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    service = ApplicationLogService(db)

    items, total = service.get_all_audit_logs(
        current_user=current_user,
        offset=offset,
        limit=limit,
        module=module,
        entity_type=entity_type,
        entity_id=entity_id,
        operation=operation,
        user_name=user_name,
        start_date=start_date,
        end_date=end_date,
    )

    return AuditLogListResponse(
        total=total,
        offset=offset,
        limit=limit,
        items=items,
    )