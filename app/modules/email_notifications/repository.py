from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.email_notifications.models import EmailNotification
from app.common.utils import utc_now
from app.modules.email_notifications.lifecycle import authentication_skip_reason


class EmailNotificationRepository:
    ELIGIBLE_STATUSES = ("PENDING", "RETRY_PENDING")

    @staticmethod
    def create(
        db: Session,
        notification: EmailNotification,
    ) -> EmailNotification:
        db.add(notification)
        db.flush()
        return notification

    @staticmethod
    def get_by_id(
        db: Session,
        notification_id: UUID,
    ) -> EmailNotification | None:
        return db.scalar(
            select(EmailNotification).where(
                EmailNotification.id == notification_id
            )
        )

    @staticmethod
    def list_pending_ids(
        db: Session,
        *,
        event_types: tuple[str, ...],
        limit: int,
    ) -> list[UUID]:
        """
        Select first attempts and retries.

        Keep the method name for compatibility with the current worker.
        Each selected ID is processed at most once in that worker cycle.
        """
        if limit <= 0:
            raise ValueError("Email batch size must be greater than zero.")

        if not event_types:
            return []

        statement = (
            select(EmailNotification.id)
            .where(
                EmailNotification.status.in_(
                    EmailNotificationRepository.ELIGIBLE_STATUSES
                ),
                EmailNotification.event_type.in_(event_types),
            )
            .order_by(
                EmailNotification.created_at.asc(),
                EmailNotification.id.asc(),
            )
            .limit(limit)
        )

        return list(db.scalars(statement).all())

    @staticmethod
    def begin_attempt(
        db: Session,
        notification_id: UUID,
        *,
        maximum_attempts: int,
    ) -> EmailNotification | None:
        """
        Lock and claim an eligible email.

        Caller must commit before contacting SMTP. This ensures the attempt
        count and PROCESSING status survive a process interruption.
        """
        if maximum_attempts < 1:
            raise ValueError("Maximum attempts must be at least one.")

        notification = db.scalar(
            select(EmailNotification)
            .where(EmailNotification.id == notification_id)
            .with_for_update()
        )

        if (
            notification is None
            or notification.status
            not in EmailNotificationRepository.ELIGIBLE_STATUSES
        ):
            return None

        skip_reason = authentication_skip_reason(db, notification, utc_now())
        if skip_reason:
            notification.status = "SKIPPED"
            notification.last_error = skip_reason
            db.flush()
            return None

        if notification.attempt_count >= maximum_attempts:
            notification.status = "FAILED"
            notification.last_error = (
                "Configured sending-attempt limit reached."
            )
            db.flush()
            return None

        notification.attempt_count += 1
        notification.status = "PROCESSING"
        notification.last_error = None
        db.flush()
        return notification

    @staticmethod
    def mark_sent(
        db: Session,
        notification: EmailNotification,
        sent_at: datetime,
    ) -> EmailNotification:
        notification.status = "SENT"
        notification.sent_at = sent_at
        notification.last_error = None
        db.flush()
        return notification

    @staticmethod
    def mark_failed(
        db: Session,
        notification: EmailNotification,
        error: str,
        *,
        retryable: bool = False,
        maximum_attempts: int = 1,
    ) -> EmailNotification:
        """
        Save a failed attempt.

        attempt_count is incremented only by begin_attempt(), never here.
        """
        notification.status = (
            "RETRY_PENDING"
            if retryable and notification.attempt_count < maximum_attempts
            else "FAILED"
        )
        notification.last_error = error
        db.flush()
        return notification
