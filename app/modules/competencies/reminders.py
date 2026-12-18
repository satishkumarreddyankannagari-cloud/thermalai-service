import logging
from datetime import date, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

import anyio
from app.common.utils import normalize_name, utc_now
from app.core.config import settings
from app.modules.competencies.models import (
    ProfessionalProfileCertificate as Certificate,
)
from app.modules.competencies.models import (
    UserProfessionalProfile as Profile,
)
from app.modules.email_notifications.service import EmailService
from app.modules.email_notifications.templates import (
    competency_expiry_template,
)
from app.modules.notifications.models import Notification
from app.modules.roles.models import Role
from app.modules.users.models import User
from sqlalchemy import case, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def _due_certificates(db: Session, today: date):
    # Legacy profiles store their only certificate on the profile.
    expiry = case(
        (Certificate.id.is_(None), Profile.expiry_date),
        else_=Certificate.expiry_date,
    )

    return db.execute(
        select(Profile, Certificate, User, Role.name)
        .join_from(Profile, User, User.id == Profile.user_id)
        .join_from(User, Role, Role.id == User.role_id)
        .where(Role.is_deleted.is_(False))
        .outerjoin(
            Certificate,
            Certificate.profile_id == Profile.id,
        )
        .where(
            Profile.verification_status == "VERIFIED",
            User.is_active.is_(True),
            User.is_deleted.is_(False),
            expiry > today,
            expiry <= today + timedelta(days=30),
        )
        .order_by(Profile.id, Certificate.id)
    ).all()


def _active_admins(db: Session) -> list[User]:
    return [
        user
        for user, role in db.execute(
            select(User, Role.name)
            .join(Role, Role.id == User.role_id)
            .where(
                User.is_active.is_(True),
                User.is_deleted.is_(False),
                Role.is_deleted.is_(False),
            )
            .order_by(User.id)
        )
        if normalize_name(role) == "ADMIN"
    ]


def _duplicate_notification(exc: IntegrityError) -> bool:
    original = exc.orig
    if original is None:
        return False
    return (
        original.args[:1] == (1062,)  # MySQL duplicate key
        or "UNIQUE constraint failed: notifications.id" in str(original)
    )


def _queue_reminder(
    db: Session,
    profile_id: UUID,
    cert: Certificate | Profile,
    owner: User,
    recipient: User,
    today: date,
) -> None:
    expiry_date = cert.expiry_date
    if expiry_date is None:
        return
    days = (expiry_date - today).days

    if not 1 <= days <= 30:
        return

    milestone = 7 if days <= 7 else 30
    certificate_name = (cert.certification_name or "").strip()
    if not certificate_name:
        return
    key = uuid5(
        NAMESPACE_URL,
        f"thermalai/expiry/{cert.id}/{expiry_date}/{milestone}/{recipient.id}",
    )

    if db.get(Notification, key) is not None:
        return

    is_owner = recipient.id == owner.id
    name = owner.name or owner.email

    prefix = "Your certificate" if is_owner else f"{name}'s certificate"

    event = "COMPETENCY_EXPIRY_REMINDER"

    notification = Notification(
        id=key,
        recipient_user_id=recipient.id,
        notification_type=event,
        title=f"Competency expires in {days} days",
        message=(f"{prefix} {certificate_name} expires on {expiry_date}."),
        metadata_json={
            "profile_id": str(profile_id),
            "certificate_id": str(cert.id),
            "days_remaining": days,
            "reminder_milestone": milestone,
            "expiry_date": expiry_date.isoformat(),
        },
        created_at=utc_now(),
    )

    # Claim the notification before queuing its email.
    claimed = False

    try:
        with db.begin_nested():
            db.add(notification)
            db.flush()

            claimed = True

            subject, body = competency_expiry_template(
                name,
                certificate_name,
                expiry_date.isoformat(),
                days,
                is_owner,
            )

            EmailService.queue_email(
                db,
                event,
                recipient.email,
                subject,
                body,
                entity_type="COMPETENCY_CERTIFICATE",
                entity_id=cert.id,
            )

    except IntegrityError as exc:
        if claimed or not _duplicate_notification(exc):
            raise

    except ValueError:
        logger.exception(
            "Invalid reminder data for recipient %s",
            recipient.id,
        )


def send_reminders(db: Session, today: date) -> None:
    due = _due_certificates(db, today)
    if not due:
        return

    admins = _active_admins(db)
    for profile, certificate, owner, role in due:
        if normalize_name(role) != "SITE_ENGINEER":
            continue
        cert = certificate or profile
        for recipient in [owner, *admins]:
            _queue_reminder(db, profile.id, cert, owner, recipient, today)


async def schedule_reminders(session_factory) -> None:
    def run():
        with session_factory() as db:
            send_reminders(db, utc_now().date())
            db.commit()

    while True:
        try:
            await anyio.to_thread.run_sync(run)

        except Exception:
            logger.exception("Competency expiry reminder job failed")

        await anyio.sleep(
            settings.COMPETENCY_REMINDER_POLL_INTERVAL_SECONDS
        )
