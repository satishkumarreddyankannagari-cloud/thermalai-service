import argparse
import logging
import signal
import time
from threading import Event

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.modules.email_notifications.repository import (
    EmailNotificationRepository,
)
from app.modules.email_notifications.service import EmailService

logger = logging.getLogger(__name__)


# Authentication eligibility is checked when claiming every send/retry.
SCHEDULED_EVENT_TYPES = (
    "USER_INVITATION",
    "PASSWORD_RESET_OTP",
    "TICKET_ASSIGNED",
    "TICKET_REASSIGNED",
    "SITE_VISIT_SCHEDULED",
    "TICKET_HOLD_REQUESTED",
    "TICKET_CANCEL_REQUESTED",
    "TICKET_EXCEPTION_REQUEST_DECIDED",
    "PRELIMINARY_ALERT",
    "REPORT_RELEASED",
    "COMPETENCY_EXPIRY_REMINDER",
)


def process_pending_emails(stop_event: Event) -> int:
    """
    Process one bounded batch.

    Returns the number of records handed to the delivery service.
    This is not a count of successfully delivered emails.
    """
    if stop_event.is_set():
        return 0

    if not settings.EMAIL_ENABLED:
        logger.info("Email delivery disabled; worker cycle skipped.")
        return 0

    # Close the selection session before starting SMTP operations.
    with SessionLocal() as db:
        notification_ids = EmailNotificationRepository.list_pending_ids(
            db=db,
            event_types=SCHEDULED_EVENT_TYPES,
            limit=settings.EMAIL_BATCH_SIZE,
        )

    if not notification_ids:
        logger.debug("No eligible pending emails.")
        return 0

    processed = 0

    for notification_id in notification_ids:
        if stop_event.is_set():
            break

        try:
            # The existing public service creates its own delivery session.
            # This outer session supplies the configured database binding.
            with SessionLocal() as db:
                EmailService.send_notification(
                    db=db,
                    notification_id=notification_id,
                )

            processed += 1

        except Exception:
            # Defensive boundary: one unexpected failure must not stop
            # processing the rest of the batch.
            logger.exception(
                "Unexpected worker error | notification_id=%s",
                notification_id,
            )

    logger.info(
        "Email worker cycle finished | selected=%s | processed=%s",
        len(notification_ids),
        processed,
    )

    return processed


def validate_settings() -> None:
    if settings.EMAIL_POLL_INTERVAL_SECONDS <= 0:
        raise ValueError(
            "EMAIL_POLL_INTERVAL_SECONDS must be greater than zero."
        )

    if settings.EMAIL_BATCH_SIZE <= 0:
        raise ValueError(
            "EMAIL_BATCH_SIZE must be greater than zero."
        )

    if settings.SMTP_TIMEOUT_SECONDS <= 0:
        raise ValueError(
            "SMTP_TIMEOUT_SECONDS must be greater than zero."
        )

    if settings.EMAIL_MAX_RETRIES < 0:
        raise ValueError(
            "EMAIL_MAX_RETRIES must be zero or greater."
        )

    if settings.EMAIL_ENABLED:
        try:
            EmailService._parse_sender(
                settings.SMTP_FROM_EMAIL
            )
        except ValueError as exc:
            raise ValueError(
                "Invalid SMTP_FROM_EMAIL configuration. "
                "Expected one mailbox, optionally with a display name."
            ) from exc

        if not settings.SMTP_HOST.strip():
            raise ValueError(
                "SMTP_HOST must be configured when email is enabled."
            )

        if not 1 <= settings.SMTP_PORT <= 65535:
            raise ValueError(
                "SMTP_PORT must be between 1 and 65535."
            )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Process Thermal AI queued email notifications."
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process one batch and exit. This sends real emails.",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    validate_settings()

    stop_event = Event()

    def request_shutdown(signum, _frame) -> None:
        logger.info(
            "Email worker shutdown requested | signal=%s",
            signum,
        )
        stop_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)

    logger.info(
        "Email worker started | interval_seconds=%s | batch_size=%s | "
        "email_enabled=%s | max_retries=%s | maximum_attempts=%s",
        settings.EMAIL_POLL_INTERVAL_SECONDS,
        settings.EMAIL_BATCH_SIZE,
        settings.EMAIL_ENABLED,
        settings.EMAIL_MAX_RETRIES,
        1 + settings.EMAIL_MAX_RETRIES,
    )

    try:
        if args.once:
            process_pending_emails(stop_event)
            return

        interval = settings.EMAIL_POLL_INTERVAL_SECONDS

        # Run the first cycle immediately.
        next_run = time.monotonic()

        while not stop_event.is_set():
            delay = max(0.0, next_run - time.monotonic())

            if stop_event.wait(delay):
                break

            try:
                process_pending_emails(stop_event)
            except Exception:
                # Database unavailability or a selection failure should
                # not permanently stop the worker.
                logger.exception("Email worker cycle failed.")

            next_run += interval
            now = time.monotonic()

            if next_run <= now:
                # Skip missed intervals after a long-running batch.
                # Never overlap batches or run catch-up bursts.
                missed_intervals = int((now - next_run) // interval) + 1
                next_run += missed_intervals * interval

    finally:
        engine.dispose()
        logger.info("Email worker stopped.")


if __name__ == "__main__":
    main()