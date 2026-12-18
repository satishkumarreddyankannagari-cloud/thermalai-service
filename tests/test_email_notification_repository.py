from datetime import datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.modules.email_notifications.models import EmailNotification
from app.modules.email_notifications.repository import EmailNotificationRepository


@pytest.fixture
def email_db():
    import app.main  # noqa: F401 - register related SQLAlchemy models

    engine = create_engine("sqlite://")
    EmailNotification.__table__.create(engine)
    with Session(engine, expire_on_commit=False) as db:
        yield db
    engine.dispose()


def _notification(**overrides):
    values = {
        "id": uuid4(),
        "event_type": "GENERAL",
        "entity_type": None,
        "entity_id": None,
        "recipient_email": "recipient@example.com",
        "cc_emails": [],
        "bcc_emails": [],
        "subject": "Test notification",
        "body": "Test message",
        "status": "PENDING",
        "attempt_count": 0,
        "last_error": None,
        "created_at": datetime(2026, 1, 1),
        "sent_at": None,
    }
    values.update(overrides)
    return EmailNotification(**values)


@pytest.mark.parametrize("maximum_attempts", [0, -1])
def test_begin_attempt_rejects_nonpositive_retry_limits(email_db, maximum_attempts):
    with pytest.raises(ValueError, match="at least one"):
        EmailNotificationRepository.begin_attempt(
            email_db, uuid4(), maximum_attempts=maximum_attempts
        )


def test_begin_attempt_returns_none_for_missing_notification(email_db):
    assert (
        EmailNotificationRepository.begin_attempt(
            email_db, uuid4(), maximum_attempts=3
        )
        is None
    )


@pytest.mark.parametrize("status", ["PROCESSING", "SENT", "FAILED", "SKIPPED"])
def test_begin_attempt_does_not_claim_ineligible_notification(email_db, status):
    notification = _notification(status=status)
    email_db.add(notification)
    email_db.commit()

    result = EmailNotificationRepository.begin_attempt(
        email_db, notification.id, maximum_attempts=3
    )

    assert result is None
    email_db.refresh(notification)
    assert notification.status == status
    assert notification.attempt_count == 0


def test_begin_attempt_skips_authentication_email_without_exact_reference(email_db):
    notification = _notification(event_type="USER_INVITATION")
    email_db.add(notification)
    email_db.commit()

    result = EmailNotificationRepository.begin_attempt(
        email_db, notification.id, maximum_attempts=3
    )

    assert result is None
    email_db.refresh(notification)
    assert notification.status == "SKIPPED"
    assert "no exact request reference" in notification.last_error


def test_begin_attempt_marks_notification_failed_when_attempt_limit_is_exhausted(
    email_db,
):
    notification = _notification(status="RETRY_PENDING", attempt_count=3)
    email_db.add(notification)
    email_db.commit()

    result = EmailNotificationRepository.begin_attempt(
        email_db, notification.id, maximum_attempts=3
    )

    assert result is None
    email_db.refresh(notification)
    assert notification.status == "FAILED"
    assert notification.attempt_count == 3
    assert notification.last_error == "Configured sending-attempt limit reached."


def test_begin_attempt_claims_once_increments_count_and_uses_row_lock(
    email_db, monkeypatch
):
    notification = _notification(
        status="RETRY_PENDING",
        attempt_count=1,
        last_error="temporary SMTP failure",
    )
    email_db.add(notification)
    email_db.commit()
    scalar = Mock(wraps=email_db.scalar)
    monkeypatch.setattr(email_db, "scalar", scalar)

    claimed = EmailNotificationRepository.begin_attempt(
        email_db, notification.id, maximum_attempts=3
    )

    assert claimed is notification
    statement = scalar.call_args.args[0]
    assert statement._for_update_arg is not None
    assert notification.status == "PROCESSING"
    assert notification.attempt_count == 2
    assert notification.last_error is None

    assert (
        EmailNotificationRepository.begin_attempt(
            email_db, notification.id, maximum_attempts=3
        )
        is None
    )
    email_db.commit()
    stored = email_db.scalar(
        select(EmailNotification).where(EmailNotification.id == notification.id)
    )
    assert stored.status == "PROCESSING"
    assert stored.attempt_count == 2


@pytest.mark.parametrize(
    ("attempt_count", "retryable", "maximum_attempts", "expected_status"),
    [
        (1, True, 3, "RETRY_PENDING"),
        (3, True, 3, "FAILED"),
        (1, False, 3, "FAILED"),
    ],
)
def test_mark_failed_respects_retryability_and_attempt_limit(
    email_db, attempt_count, retryable, maximum_attempts, expected_status
):
    notification = _notification(attempt_count=attempt_count)
    email_db.add(notification)
    email_db.commit()

    result = EmailNotificationRepository.mark_failed(
        email_db,
        notification,
        "SMTP failure",
        retryable=retryable,
        maximum_attempts=maximum_attempts,
    )

    assert result is notification
    assert notification.status == expected_status
    assert notification.attempt_count == attempt_count
    assert notification.last_error == "SMTP failure"
