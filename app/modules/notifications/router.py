from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_permission
from app.modules.notifications.schemas import (
    NotificationListResponse,
    NotificationMarkAllReadResponse,
    NotificationResponse,
    NotificationUnreadCountResponse,
)
from app.modules.notifications.service import NotificationService
from app.modules.users.models import User

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


@router.get("", response_model=NotificationListResponse)
def get_my_notifications(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_permission("NOTIFICATIONS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return NotificationService(db).get_my_notifications(
        current_user, limit, offset
    )


@router.get("/unread-count", response_model=NotificationUnreadCountResponse)
def get_unread_count(
    current_user: User = Depends(require_permission("NOTIFICATIONS_UNREAD_COUNT_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    count = NotificationService(db).get_unread_count(current_user)
    return {"unread_count": count}


@router.patch("/read-all", response_model=NotificationMarkAllReadResponse)
def mark_all_as_read(
    current_user: User = Depends(require_permission("NOTIFICATIONS_READ_ALL_PATCH")),
    db: Session = Depends(get_db),
):
    count = NotificationService(db).mark_all_as_read(current_user)
    return {"updated_count": count}


@router.patch("/{notification_id}/read", response_model=NotificationResponse)
def mark_as_read(
    notification_id: UUID,
    current_user: User = Depends(require_permission("NOTIFICATIONS_READ_PATCH")),
    db: Session = Depends(get_db),
):
    return NotificationService(db).mark_as_read(current_user, notification_id)
