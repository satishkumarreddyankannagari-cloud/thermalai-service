from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.core.exceptions import AppException
from app.modules.notifications.models import Notification
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.schemas import NotificationListResponse
from app.modules.users.models import User


class NotificationService:
    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def create_in_transaction(
        db: Session,
        *,
        recipient_user_id: UUID,
        actor_user_id: UUID | None,
        ticket_id: UUID | None,
        notification_type: str,
        title: str,
        message: str,
        metadata_json: dict | None = None,
        created_at: datetime | None = None,
    ) -> Notification:
        """Add a notification without committing the caller's transaction."""
        return NotificationRepository.create(
            db,
            Notification(
                recipient_user_id=recipient_user_id,
                actor_user_id=actor_user_id,
                ticket_id=ticket_id,
                notification_type=notification_type,
                title=title,
                message=message,
                metadata_json=metadata_json,
                is_read=False,
                created_at=created_at or utc_now(),
            ),
        )

    def get_my_notifications(
        self, current_user: User, limit: int = 20, offset: int = 0
    ) -> NotificationListResponse:
        items = NotificationRepository.list_for_recipient(
            self.db, current_user.id, limit, offset
        )
        unread_count = NotificationRepository.count_unread(
            self.db, current_user.id
        )
        total_count = NotificationRepository.count_total(
            self.db, current_user.id
        )
        return NotificationListResponse(
            items=items,
            unread_count=unread_count,
            total_count=total_count,
        )

    def get_unread_count(self, current_user: User) -> int:
        return NotificationRepository.count_unread(self.db, current_user.id)

    def mark_as_read(
        self, current_user: User, notification_id: UUID
    ) -> Notification:
        notification = NotificationRepository.get_for_recipient(
            self.db, notification_id, current_user.id
        )
        if notification is None:
            raise AppException("Notification not found.", status_code=404)

        NotificationRepository.mark_read(
            notification,
            utc_now(),
        )
        self.db.commit()
        self.db.refresh(notification)
        return notification

    def mark_all_as_read(self, current_user: User) -> int:
        updated_count = NotificationRepository.mark_all_read(
            self.db,
            current_user.id,
            utc_now(),
        )
        self.db.commit()
        return updated_count
