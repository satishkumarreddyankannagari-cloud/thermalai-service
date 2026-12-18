"""Eligibility of time-sensitive authentication mail at delivery time."""

from datetime import datetime

from sqlalchemy.orm import Session

from app.modules.auth.models import PasswordResetOTP, UserInvitation
from app.modules.email_notifications.models import EmailNotification
from app.modules.users.models import User


def authentication_skip_reason(
    db: Session, notification: EmailNotification, now: datetime
) -> str | None:
    event = notification.event_type
    # entity_type is a functional category.
    # event_type determines the table referenced by entity_id.
    reference = {
        "PASSWORD_RESET_OTP": ("AUTHENTICATION", PasswordResetOTP),
        "USER_INVITATION": ("USER", UserInvitation),
    }.get(event)

    if reference is None:
        return None

    expected_entity_type, model = reference

    # Old queued messages cannot safely be matched to a particular secret.
    if notification.entity_type != expected_entity_type or notification.entity_id is None:
        return "Authentication email has no exact request reference; request a new email."

    record = db.get(model, notification.entity_id)
    if record is None:
        return "Authentication request no longer exists."
    if record.revoked_at is not None:
        return "Authentication request was revoked or replaced."
    if now >= record.expires_at:
        return "Authentication request has expired."

    user = db.get(User, record.user_id)
    if user is None or user.is_deleted:
        return "Recipient account no longer exists."
    if user.email.strip().casefold() != notification.recipient_email.strip().casefold():
        return "Recipient email no longer matches the account."

    if event == "USER_INVITATION":
        if record.accepted_at is not None or user.is_active:
            return "Invitation was accepted or the account is already active."
    else:
        if not user.is_active:
            return "Recipient account is inactive."
        if record.used_at is not None or record.verified_at is not None:
            return "Password reset code was already verified or used."
        if record.attempts >= 5:
            return "Password reset code has exhausted its verification attempts."

    return None
