import logging
import smtplib
import ssl
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from uuid import UUID

from cryptography.fernet import Fernet
from sqlalchemy.orm import Session
from app.modules.email_notifications.renderer import HTML_BODY_MARKER
from app.common.utils import create_tls_context, utc_now
from app.common.utils import utc_now
from app.core.config import settings
from app.modules.email_notifications.models import EmailNotification
from app.modules.email_notifications.renderer import HTML_BODY_MARKER
from app.modules.email_notifications.repository import (
    EmailNotificationRepository,
)
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class EmailService:
    SENSITIVE_EVENTS = frozenset(
        {
            "USER_INVITATION",
            "PASSWORD_RESET",
            "PASSWORD_RESET_OTP",
        }
    )

    # =========================================================
    # VALIDATION
    # =========================================================

    @staticmethod
    def _validate_address(value: str) -> str:
        """
        Accept one bare ASCII email address.

        Display-name forms and comma-separated address strings are
        intentionally not accepted. CC/BCC must be supplied as lists.
        This validates syntax, not mailbox existence.
        """
        if not isinstance(value, str):
            raise ValueError("Email address must be a string.")

        value = value.strip()

        if not value or len(value) > 320:
            raise ValueError("Email address is empty or too long.")

        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Email address contains invalid characters.")

        try:
            value.encode("ascii")
            parsed = Address(addr_spec=value)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("Invalid email address.") from exc

        if not parsed.username or not parsed.domain:
            raise ValueError("Email address must contain a mailbox and domain.")

        return parsed.addr_spec

    @staticmethod
    def _parse_sender(value: str) -> tuple[Address, str]:
        """
        Accept one sender mailbox, optionally with a display name.

        Returns:
            A From-header address preserving the display name.
            A bare mailbox for the SMTP envelope.
        """
        if not isinstance(value, str):
            raise ValueError("SMTP_FROM_EMAIL must be a string.")

        # Check before stripping so trailing newlines are rejected too.
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError(
                "SMTP_FROM_EMAIL contains control characters."
            )

        value = value.strip()

        if not value:
            raise ValueError("SMTP_FROM_EMAIL is empty.")

        try:
            probe = EmailMessage()
            probe["From"] = value
            header = probe["From"]

            # The email parser may recover malformed input and report
            # defects instead of raising an exception. Reject those cases.
            if header.defects or len(header.addresses) != 1:
                raise ValueError(
                    "Expected one valid sender mailbox."
                )

            # A configured sender must be one mailbox, not an address group.
            if any(
                group.display_name is not None
                for group in header.groups
            ):
                raise ValueError(
                    "Sender groups are not supported."
                )

            parsed = header.addresses[0]

            mailbox = EmailService._validate_address(
                parsed.addr_spec
            )

            sender_header = Address(
                display_name=parsed.display_name,
                addr_spec=mailbox,
            )

        except (ValueError, IndexError, HeaderParseError) as exc:
            raise ValueError(
                "SMTP_FROM_EMAIL must contain one valid mailbox, "
                "optionally with a display name."
            ) from exc

        return sender_header, mailbox

    @staticmethod
    def _normalize_recipients(
        recipient_email: str,
        cc_emails: list[str] | None,
        bcc_emails: list[str] | None,
    ) -> tuple[str, list[str], list[str]]:
        """
        Deduplicate in To -> CC -> BCC order.

        Domain comparison is case-insensitive. The mailbox portion is
        preserved because its case sensitivity depends on the provider.
        """
        primary = EmailService._validate_address(recipient_email)

        def address_key(address: str) -> tuple[str, str]:
            parsed = Address(addr_spec=address)
            return parsed.username, parsed.domain.casefold()

        seen = {address_key(primary)}

        def normalize(values: list[str] | None) -> list[str]:
            if values is None:
                return []

            if not isinstance(values, list):
                raise ValueError("CC and BCC recipients must be lists.")

            result: list[str] = []

            for value in values:
                address = EmailService._validate_address(value)
                key = address_key(address)

                if key not in seen:
                    seen.add(key)
                    result.append(address)

            return result

        cc = normalize(cc_emails)
        bcc = normalize(bcc_emails)

        return primary, cc, bcc

    # =========================================================
    # QUEUE EMAIL IN THE CALLER'S TRANSACTION
    # =========================================================

    @staticmethod
    def queue_email(
        db: Session,
        event_type: str,
        recipient_email: str,
        subject: str,
        body: str,
        *,
        entity_type: str | None = None,
        entity_id: UUID | str | None = None,
        cc_emails: list[str] | None = None,
        bcc_emails: list[str] | None = None,
    ) -> EmailNotification:
        event_type = event_type.strip()

        if not event_type or len(event_type) > 50:
            raise ValueError("event_type must contain 1 to 50 characters.")

        if not isinstance(subject, str):
            raise ValueError("Email subject must be a string.")

        subject = subject.strip()

        if not subject or len(subject) > 255:
            raise ValueError("Email subject must contain 1 to 255 characters.")

        if any(ord(char) < 32 or ord(char) == 127 for char in subject):
            raise ValueError("Email subject contains invalid characters.")

        if not isinstance(body, str) or not body.strip():
            raise ValueError("Email body must not be empty.")

        if entity_type is not None:
            entity_type = entity_type.strip().upper()

            if not entity_type or len(entity_type) > 50:
                raise ValueError(
                    "entity_type must contain 1 to 50 characters."
                )

        if (entity_type is None) != (entity_id is None):
            raise ValueError(
                "Provide both entity_type and entity_id, or neither."
            )

        if entity_id is not None:
            entity_id = UUID(str(entity_id))

        recipient_email, cc, bcc = EmailService._normalize_recipients(
            recipient_email,
            cc_emails,
            bcc_emails,
        )

        # Invitation links and reset codes belong only to the intended user.
        if event_type in EmailService.SENSITIVE_EVENTS and (cc or bcc):
            raise ValueError(
                "Invitation and password-reset emails cannot have CC/BCC."
            )

        stored_body = body

        if event_type in EmailService.SENSITIVE_EVENTS:
            stored_body = EmailService._encrypt_invitation_body(body)

        notification = EmailNotification(
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            recipient_email=recipient_email,
            cc_emails=cc or None,
            bcc_emails=bcc or None,
            subject=subject,
            body=stored_body,
            status="PENDING",
            attempt_count=0,
            created_at=utc_now(),
        )

        # Add + flush only. The business service commits everything together.
        return EmailNotificationRepository.create(
            db=db,
            notification=notification,
        )

    # =========================================================
    # SEND AN ALREADY-COMMITTED EMAIL
    # =========================================================

    @staticmethod
    def send_notification(
        db: Session,
        notification_id: UUID,
    ) -> None:
        """
        Call only after the business transaction commits.

        Uses an independent delivery session. Never commits or rolls back
        the caller's business session.
        """
        if not settings.EMAIL_ENABLED:
            return

        try:
            with Session(bind=db.get_bind()) as delivery_db:
                EmailService._send_pending(
                    delivery_db,
                    notification_id,
                )
        except Exception:
            logger.exception(
                "Email processing failed | notification_id=%s",
                notification_id,
            )

    @staticmethod
    def _build_message(
        notification: EmailNotification,
    ) -> tuple[EmailMessage, str, list[str]]:
        recipient, cc, bcc = EmailService._normalize_recipients(
            notification.recipient_email,
            notification.cc_emails,
            notification.bcc_emails,
        )

        if notification.event_type in EmailService.SENSITIVE_EVENTS:
            if cc or bcc:
                raise ValueError(
                    "Sensitive emails cannot have CC/BCC recipients."
                )

            email_body = EmailService._decrypt_invitation_body(
                notification.body
            )
        else:
            email_body = notification.body

        sender_header, sender = EmailService._parse_sender(
            settings.SMTP_FROM_EMAIL
        )

        message = EmailMessage()
        message["Subject"] = notification.subject
        message["From"] = sender_header
        message["To"] = recipient

        if cc:
            message["Cc"] = ", ".join(cc)

        # BCC addresses appear only in the SMTP envelope.
        recipients = [recipient, *cc, *bcc]

        if email_body.startswith(HTML_BODY_MARKER):
            html_document = email_body[
                len(HTML_BODY_MARKER):
            ].lstrip("\r\n")

            message.set_content(
                html_document,
                subtype="html",
                charset="utf-8",
            )
        else:
            message.set_content(
                email_body,
                subtype="plain",
                charset="utf-8",
            )

        return message, sender, recipients

    @staticmethod
    def _classify_failure(
        exc: Exception,
        *,
        submission_started: bool,
    ) -> str:
        """
        Return RETRY, FAILED, or UNKNOWN.

        UNKNOWN means SMTP acceptance may have occurred. It must not
        trigger an automatic resend.
        """
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            codes = [
                int(details[0])
                for details in exc.recipients.values()
            ]

            # No recipients were accepted. Retry only if every rejection
            # was temporary. Mixed permanent/temporary failures need review.
            if codes and all(400 <= code < 500 for code in codes):
                return "RETRY"

            return "FAILED"

        if isinstance(exc, smtplib.SMTPResponseException):
            # Includes explicit SMTP rejection after DATA: a negative
            # response is different from losing the response altogether.
            return (
                "RETRY"
                if 400 <= exc.smtp_code < 500
                else "FAILED"
            )

        if isinstance(exc, ssl.SSLError):
            return "UNKNOWN" if submission_started else "FAILED"

        if isinstance(
            exc,
            (smtplib.SMTPServerDisconnected, OSError),
        ):
            # Connection failure before submitting the message is safe
            # to retry. Disconnection during submission is ambiguous.
            return "UNKNOWN" if submission_started else "RETRY"

        # Validation, decryption, unsupported SMTP features, and other
        # non-transient errors should not repeatedly consume attempts.
        return "UNKNOWN" if submission_started else "FAILED"

    @staticmethod
    def _send_pending(
        db: Session,
        notification_id: UUID,
    ) -> None:
        if not settings.EMAIL_ENABLED:
            return

        maximum_attempts = 1 + settings.EMAIL_MAX_RETRIES

        notification = EmailNotificationRepository.begin_attempt(
            db=db,
            notification_id=notification_id,
            maximum_attempts=maximum_attempts,
        )

        # Persist the attempt before any external send. Also commits a
        # terminal FAILED status when a changed limit is already exceeded.
        db.commit()

        if notification is None:
            return

        attempt_number = notification.attempt_count
        smtp = None
        submission_started = False

        try:
            if settings.SMTP_TIMEOUT_SECONDS <= 0:
                raise ValueError(
                    "SMTP timeout must be greater than zero."
                )

            message, sender, recipients = EmailService._build_message(
                notification
            )

            smtp = smtplib.SMTP(
                settings.SMTP_HOST,
                settings.SMTP_PORT,
                timeout=settings.SMTP_TIMEOUT_SECONDS,
            )
            smtp.starttls(context=create_tls_context(settings.SMTP_CA_BUNDLE))
            smtp.login(
                settings.SMTP_USERNAME,
                settings.SMTP_PASSWORD,
            )

            submission_started = True
            refused = smtp.send_message(
                message,
                from_addr=sender,
                to_addrs=recipients,
            )

        except Exception as exc:
            outcome = EmailService._classify_failure(
                exc,
                submission_started=submission_started,
            )

            # Avoid logging provider exception text: it may contain
            # recipient addresses or other sensitive information.
            logger.warning(
                "Email attempt unsuccessful | notification_id=%s | "
                "attempt=%s | outcome=%s | error_type=%s",
                notification_id,
                attempt_number,
                outcome,
                type(exc).__name__,
            )

            EmailService._record_failure(
                db=db,
                notification_id=notification_id,
                outcome=outcome,
                error=EmailService._safe_failure_description(exc),
                maximum_attempts=maximum_attempts,
            )
            return

        finally:
            if smtp is not None:
                # Failure closing SMTP does not undo an accepted message.
                try:
                    smtp.quit()
                except Exception:
                    try:
                        smtp.close()
                    except Exception:
                        pass

        try:
            EmailNotificationRepository.mark_sent(
                db=db,
                notification=notification,
                sent_at=utc_now(),
            )

            if refused:
                codes = sorted(
                    {str(details[0]) for details in refused.values()}
                )
                notification.last_error = (
                    "Partial SMTP acceptance: "
                    f"{len(refused)} of {len(recipients)} recipients refused; "
                    f"SMTP codes: {', '.join(codes)}."
                )

            db.commit()

        except Exception:
            db.rollback()

            # PROCESSING was committed before SMTP. If this write fails,
            # the worker will not automatically select the row again.
            logger.exception(
                "SMTP accepted email but outcome persistence failed; "
                "review required | notification_id=%s",
                notification_id,
            )
            return

        logger.info(
            "Email accepted by SMTP | notification_id=%s | "
            "attempt=%s | refused_count=%s",
            notification_id,
            attempt_number,
            len(refused),
        )

    @staticmethod
    def _record_failure(
        db: Session,
        notification_id: UUID,
        *,
        outcome: str,
        error: str,
        maximum_attempts: int,
    ) -> None:
        try:
            db.rollback()

            notification = EmailNotificationRepository.get_by_id(
                db=db,
                notification_id=notification_id,
            )

            if notification is None or notification.status != "PROCESSING":
                return

            if outcome == "UNKNOWN":
                notification.status = "DELIVERY_UNKNOWN"
                notification.last_error = (
                    f"{error} SMTP acceptance is uncertain; "
                    "automatic retry stopped."
                )
                db.flush()
            else:
                EmailNotificationRepository.mark_failed(
                    db=db,
                    notification=notification,
                    error=error,
                    retryable=outcome == "RETRY",
                    maximum_attempts=maximum_attempts,
                )

            result_status = notification.status
            db.commit()

            logger.info(
                "Email attempt outcome saved | notification_id=%s | "
                "status=%s",
                notification_id,
                result_status,
            )

        except Exception:
            db.rollback()
            logger.exception(
                "Could not persist email failure; review required | "
                "notification_id=%s",
                notification_id,
            )

    @staticmethod
    def _safe_failure_description(exc: Exception) -> str:
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            codes = sorted(
                {str(details[0]) for details in exc.recipients.values()}
            )
            return (
                "SMTP rejected all recipients; codes: "
                f"{', '.join(codes)}."
            )

        if isinstance(exc, smtplib.SMTPResponseException):
            return (
                f"{type(exc).__name__}: SMTP code {exc.smtp_code}."
            )

        return f"Email send failed: {type(exc).__name__}."

    # =========================================================
    # SENSITIVE EMAIL CONTENT
    # =========================================================

    @staticmethod
    def _encrypt_invitation_body(body: str) -> str:
        key = settings.INVITATION_EMAIL_ENCRYPTION_KEY

        if not key:
            raise RuntimeError(
                "Invitation email encryption key is not configured."
            )

        return Fernet(key.encode()).encrypt(
            body.encode()
        ).decode()

    @staticmethod
    def _decrypt_invitation_body(body: str) -> str:
        key = settings.INVITATION_EMAIL_ENCRYPTION_KEY

        if not key:
            raise RuntimeError(
                "Invitation email encryption key is not configured."
            )

        return Fernet(key.encode()).decrypt(
            body.encode()
        ).decode()