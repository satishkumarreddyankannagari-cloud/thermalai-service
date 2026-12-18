from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification


class NotificationRepository:
    @staticmethod
    def create(db: Session, notification: Notification) -> Notification:
        db.add(notification)
        db.flush()
        return notification

    @staticmethod
    def get_for_recipient(
        db: Session, notification_id: UUID, recipient_user_id: UUID
    ) -> Notification | None:
        statement = select(Notification).where(
            Notification.id == notification_id,
            Notification.recipient_user_id == recipient_user_id,
        )
        return db.scalar(statement)

    @staticmethod
    def list_for_recipient(
        db: Session, recipient_user_id: UUID, limit: int = 20, offset: int = 0
    ) -> list[Notification]:
        statement = (
            select(Notification)
            .where(Notification.recipient_user_id == recipient_user_id)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(db.scalars(statement).all())

    @staticmethod
    def count_total(db: Session, recipient_user_id: UUID) -> int:
        statement = select(func.count(Notification.id)).where(
            Notification.recipient_user_id == recipient_user_id
        )
        return int(db.scalar(statement) or 0)

    @staticmethod
    def count_unread(db: Session, recipient_user_id: UUID) -> int:
        statement = select(func.count(Notification.id)).where(
            Notification.recipient_user_id == recipient_user_id,
            Notification.is_read.is_(False),
        )
        return int(db.scalar(statement) or 0)

    @staticmethod
    def mark_read(notification: Notification, read_at: datetime) -> Notification:
        if not notification.is_read:
            notification.is_read = True
            notification.read_at = read_at
        return notification

    @staticmethod
    def mark_all_read(
        db: Session, recipient_user_id: UUID, read_at: datetime
    ) -> int:
        statement = select(Notification).where(
            Notification.recipient_user_id == recipient_user_id,
            Notification.is_read.is_(False),
        )
        notifications = db.scalars(statement).all()
        for notification in notifications:
            notification.is_read = True
            notification.read_at = read_at
        db.flush()
        return len(notifications)
