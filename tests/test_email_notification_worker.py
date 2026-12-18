from contextlib import nullcontext
from threading import Event
from unittest.mock import Mock

from app.modules.email_notifications import worker


def test_process_pending_emails_returns_zero_when_stopped(monkeypatch):
    list_pending = Mock()
    monkeypatch.setattr(
        worker.EmailNotificationRepository, "list_pending_ids", list_pending
    )

    stop_event = Event()
    stop_event.set()

    assert worker.process_pending_emails(stop_event) == 0
    list_pending.assert_not_called()


def test_process_pending_emails_returns_zero_when_email_is_disabled(monkeypatch):
    monkeypatch.setattr(worker.settings, "EMAIL_ENABLED", False)
    session_local = Mock()
    monkeypatch.setattr(worker, "SessionLocal", session_local)

    assert worker.process_pending_emails(Event()) == 0
    session_local.assert_not_called()


def test_process_pending_emails_skips_delivery_when_no_notifications_exist(
    monkeypatch,
):
    monkeypatch.setattr(worker.settings, "EMAIL_ENABLED", True)
    db = object()
    monkeypatch.setattr(worker, "SessionLocal", lambda: nullcontext(db))
    list_pending = Mock(return_value=[])
    monkeypatch.setattr(
        worker.EmailNotificationRepository, "list_pending_ids", list_pending
    )
    send_notification = Mock()
    monkeypatch.setattr(worker.EmailService, "send_notification", send_notification)

    assert worker.process_pending_emails(Event()) == 0
    list_pending.assert_called_once_with(
        db=db,
        event_types=worker.SCHEDULED_EVENT_TYPES,
        limit=worker.settings.EMAIL_BATCH_SIZE,
    )
    send_notification.assert_not_called()


def test_process_pending_emails_continues_after_an_unexpected_delivery_error(
    monkeypatch,
):
    monkeypatch.setattr(worker.settings, "EMAIL_ENABLED", True)
    notification_ids = ["first", "second"]
    monkeypatch.setattr(
        worker,
        "SessionLocal",
        lambda: nullcontext(object()),
    )
    monkeypatch.setattr(
        worker.EmailNotificationRepository,
        "list_pending_ids",
        Mock(return_value=notification_ids),
    )
    send_notification = Mock(side_effect=[RuntimeError("unexpected"), None])
    monkeypatch.setattr(worker.EmailService, "send_notification", send_notification)

    processed = worker.process_pending_emails(Event())

    assert processed == 1
    assert [
        call.kwargs["notification_id"] for call in send_notification.call_args_list
    ] == ["first", "second"]
