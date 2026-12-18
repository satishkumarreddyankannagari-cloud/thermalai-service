from datetime import date, datetime, timedelta
from uuid import uuid4

import anyio
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.modules.competencies.models import (
    ProfessionalProfileCertificate as Certificate,
)
from app.modules.competencies.models import UserProfessionalProfile as Profile
from app.modules.competencies import reminders
from app.modules.email_notifications.service import EmailService
from app.modules.notifications.models import Notification
from app.modules.roles.models import Role
from app.modules.users.models import User


@pytest.fixture
def db():
    import app.main  # noqa: F401 - register related SQLAlchemy models

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


@pytest.fixture
def queued_emails(monkeypatch):
    calls = []

    def queue_email(db, event_type, recipient_email, subject, body, **kwargs):
        calls.append(
            (db, event_type, recipient_email, subject, body, kwargs)
        )

    monkeypatch.setattr(
        EmailService, "queue_email", staticmethod(queue_email)
    )
    return calls


def _role(db, name):
    role = Role(
        id=uuid4(),
        parent_id=None,
        name=name,
        description=None,
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
        is_deleted=False,
        deleted_at=None,
    )
    db.add(role)
    db.flush()
    return role


def _user(db, role, **overrides):
    values = {
        "id": uuid4(),
        "first_name": "Test",
        "last_name": "Engineer",
        "email": f"{uuid4()}@example.com",
        "password_hash": "not-used",
        "country_code": "+1",
        "phone": str(uuid4()),
        "country": "US",
        "state": None,
        "city": "Austin",
        "postal_code": None,
        "timezone": "UTC",
        "role_id": role.id,
        "created_at": datetime(2026, 1, 1),
        "updated_at": None,
        "is_active": True,
        "is_deleted": False,
        "deleted_at": None,
    }
    values.update(overrides)
    user = User(**values)
    db.add(user)
    db.flush()
    return user


def _profile(db, user, expiry_date, certification_name="Safety Certificate"):
    profile = Profile(
        id=uuid4(),
        user_id=user.id,
        application_type_id=uuid4(),
        certification_name=certification_name,
        expiry_date=expiry_date,
        verification_status="VERIFIED",
        created_at=datetime(2026, 1, 1),
    )
    db.add(profile)
    db.flush()
    return profile


def test_queue_reminder_uses_stable_id_and_owner_milestone(
    db, queued_emails
):
    today = date(2026, 1, 1)
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    profile = _profile(db, owner, today + timedelta(days=7))

    reminders._queue_reminder(db, profile.id, profile, owner, owner, today)
    reminder = db.scalar(select(Notification))

    assert reminder is not None
    assert reminder.recipient_user_id == owner.id
    assert reminder.title == "Competency expires in 7 days"
    assert reminder.message == "Your certificate Safety Certificate expires on 2026-01-08."
    assert reminder.metadata_json == {
        "profile_id": str(profile.id),
        "certificate_id": str(profile.id),
        "days_remaining": 7,
        "reminder_milestone": 7,
        "expiry_date": "2026-01-08",
    }
    assert len(queued_emails) == 1
    assert queued_emails[0][1] == "COMPETENCY_EXPIRY_REMINDER"
    assert queued_emails[0][2] == owner.email
    assert queued_emails[0][5]["entity_id"] == profile.id

    reminders._queue_reminder(db, profile.id, profile, owner, owner, today)
    assert db.scalar(select(Notification.id)) == reminder.id
    assert len(queued_emails) == 1


def test_queue_reminder_uses_admin_name_and_thirty_day_milestone(
    db, queued_emails
):
    today = date(2026, 1, 1)
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    admin = _user(db, _role(db, "ADMIN"))
    certificate = type(
        "CertificateStub",
        (),
        {
            "id": uuid4(),
            "expiry_date": today + timedelta(days=8),
            "certification_name": "Electrical License",
        },
    )()

    reminders._queue_reminder(
        db, uuid4(), certificate, owner, admin, today
    )
    notification = db.scalar(select(Notification))

    assert notification.recipient_user_id == admin.id
    assert notification.title == "Competency expires in 8 days"
    assert notification.message.startswith("Test Engineer's certificate ")
    assert notification.metadata_json["reminder_milestone"] == 30
    assert queued_emails[0][2] == admin.email


@pytest.mark.parametrize(
    ("expiry_offset", "certification_name"),
    [(0, "Safety Certificate"), (31, "Safety Certificate"), (1, "  ")],
)
def test_queue_reminder_ignores_out_of_window_or_unnamed_certificate(
    db, queued_emails, expiry_offset, certification_name
):
    today = date(2026, 1, 1)
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    certificate = type(
        "CertificateStub",
        (),
        {
            "id": uuid4(),
            "expiry_date": today + timedelta(days=expiry_offset),
            "certification_name": certification_name,
        },
    )()

    reminders._queue_reminder(db, uuid4(), certificate, owner, owner, today)

    assert db.scalar(select(Notification.id)) is None
    assert queued_emails == []


def test_queue_reminder_ignores_missing_expiry(db, queued_emails):
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    certificate = type(
        "CertificateStub",
        (),
        {"id": uuid4(), "expiry_date": None, "certification_name": "Certificate"},
    )()

    reminders._queue_reminder(
        db, uuid4(), certificate, owner, owner, date(2026, 1, 1)
    )

    assert db.scalar(select(Notification.id)) is None
    assert queued_emails == []


def test_queue_reminder_logs_invalid_template_data(db, queued_emails, monkeypatch):
    today = date(2026, 1, 1)
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    profile = _profile(db, owner, today + timedelta(days=5))

    def invalid_template(*_args):
        raise ValueError("invalid template input")

    monkeypatch.setattr(reminders, "competency_expiry_template", invalid_template)
    reminders._queue_reminder(db, profile.id, profile, owner, owner, today)

    assert db.scalar(select(Notification.id)) is None
    assert queued_emails == []


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        (Exception("UNIQUE constraint failed: notifications.id"), True),
        (Exception(1062, "duplicate key"), True),
        (Exception("foreign key violation"), False),
        (None, False),
    ],
)
def test_duplicate_notification_classifier(original, expected):
    error = IntegrityError("insert", {}, original)

    assert reminders._duplicate_notification(error) is expected


def test_queue_reminder_ignores_duplicate_insert_race(db, queued_emails, monkeypatch):
    today = date(2026, 1, 1)
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    profile = _profile(db, owner, today + timedelta(days=5))
    original_flush = db.flush
    flush_count = 0

    def duplicate_on_insert(*args, **kwargs):
        nonlocal flush_count
        flush_count += 1
        if flush_count == 2:
            raise IntegrityError(
                "insert",
                {},
                Exception("UNIQUE constraint failed: notifications.id"),
            )
        return original_flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", duplicate_on_insert)
    reminders._queue_reminder(db, profile.id, profile, owner, owner, today)

    assert flush_count == 2
    assert queued_emails == []
    assert db.scalar(select(Notification.id)) is None


def test_queue_reminder_reraises_nonduplicate_database_failure(
    db, queued_emails, monkeypatch
):
    today = date(2026, 1, 1)
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    profile = _profile(db, owner, today + timedelta(days=5))

    def fail_insert(*_args, **_kwargs):
        raise IntegrityError("insert", {}, Exception("foreign key violation"))

    monkeypatch.setattr(db, "flush", fail_insert)
    with pytest.raises(IntegrityError, match="foreign key violation"):
        reminders._queue_reminder(db, profile.id, profile, owner, owner, today)

    assert queued_emails == []


def test_queue_reminder_reraises_failure_after_notification_claim(
    db, queued_emails, monkeypatch
):
    today = date(2026, 1, 1)
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    profile = _profile(db, owner, today + timedelta(days=5))

    def fail_queue(*_args, **_kwargs):
        raise IntegrityError(
            "insert",
            {},
            Exception("UNIQUE constraint failed: email_notifications.id"),
        )

    monkeypatch.setattr(EmailService, "queue_email", staticmethod(fail_queue))
    with pytest.raises(IntegrityError, match="email_notifications.id"):
        reminders._queue_reminder(db, profile.id, profile, owner, owner, today)

    assert db.scalar(select(Notification.id)) is None


def test_active_admins_excludes_inactive_or_deleted_accounts(db):
    active_admin = _user(db, _role(db, " admin "))
    inactive_admin = _user(
        db, _role(db, "ADMIN"), is_active=False
    )
    deleted_admin = _user(db, _role(db, "ADMIN"), is_deleted=True)
    other_role_user = _user(db, _role(db, "CUSTOMER"))

    admins = reminders._active_admins(db)

    assert [user.id for user in admins] == [active_admin.id]
    assert inactive_admin not in admins
    assert deleted_admin not in admins
    assert other_role_user not in admins


def test_send_reminders_returns_without_candidates(db, queued_emails):
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    _profile(
        db,
        owner,
        date(2026, 3, 1),
        certification_name="Not yet due",
    )

    reminders.send_reminders(db, date(2026, 1, 1))

    assert db.scalar(select(Notification.id)) is None
    assert queued_emails == []


def test_send_reminders_pairs_legacy_and_multiple_certificates(
    db, queued_emails
):
    today = date(2026, 1, 1)
    owner = _user(db, _role(db, "SITE_ENGINEER"))
    admin = _user(db, _role(db, "ADMIN"))
    legacy = _profile(db, owner, today + timedelta(days=5), "Legacy")
    current = _profile(db, owner, None, "First certificate")
    first = Certificate(
        id=uuid4(),
        profile_id=current.id,
        sort_order=1,
        certification_name="First certificate",
        expiry_date=today + timedelta(days=10),
        created_at=datetime(2026, 1, 1),
    )
    second = Certificate(
        id=uuid4(),
        profile_id=current.id,
        sort_order=2,
        certification_name="Second certificate",
        expiry_date=today + timedelta(days=30),
        created_at=datetime(2026, 1, 1),
    )
    db.add_all([first, second])
    db.flush()

    reminders.send_reminders(db, today)

    notifications = db.scalars(select(Notification)).all()
    assert len(notifications) == 6
    assert len(queued_emails) == 6
    assert {row.recipient_user_id for row in notifications} == {
        owner.id,
        admin.id,
    }
    assert {row.metadata_json["certificate_id"] for row in notifications} == {
        str(legacy.id),
        str(first.id),
        str(second.id),
    }


def test_send_reminders_skips_non_engineers_and_returns_when_none_are_due(
    db, queued_emails
):
    today = date(2026, 1, 1)
    other = _user(db, _role(db, "CUSTOMER"))
    _profile(db, other, today + timedelta(days=5))

    reminders.send_reminders(db, today)

    assert db.scalar(select(Notification.id)) is None
    assert queued_emails == []


def test_schedule_reminders_commits_each_poll_and_uses_utc_date(
    db, monkeypatch
):
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    created_id = uuid4()
    expected_today = date(2026, 2, 3)
    monkeypatch.setattr(
        reminders, "utc_now", lambda: datetime(2026, 2, 3, 10, 0)
    )
    calls = []

    def send(db_session, today):
        calls.append(today)
        db_session.add(
            Notification(
                id=created_id,
                recipient_user_id=uuid4(),
                notification_type="TEST",
                title="Committed",
                message="Scheduler ran",
                metadata_json={},
                created_at=datetime(2026, 2, 3),
            )
        )

    class StopPolling(Exception):
        pass

    async def stop_after_first_poll(_seconds):
        raise StopPolling()

    monkeypatch.setattr(reminders, "send_reminders", send)
    monkeypatch.setattr(reminders.anyio, "sleep", stop_after_first_poll)

    with pytest.raises(StopPolling):
        anyio.run(reminders.schedule_reminders, factory)

    with Session(db.get_bind()) as verify_db:
        assert verify_db.get(Notification, created_id) is not None
    assert calls == [expected_today]


def test_schedule_reminders_logs_poll_failure_and_continues(db, monkeypatch):
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)

    def fail_poll(*_args):
        raise RuntimeError("database temporarily unavailable")

    class StopPolling(Exception):
        pass

    async def stop_after_failed_poll(_seconds):
        raise StopPolling()

    logged = []
    monkeypatch.setattr(reminders, "send_reminders", fail_poll)
    monkeypatch.setattr(
        reminders.logger, "exception", lambda message: logged.append(message)
    )
    monkeypatch.setattr(reminders.anyio, "sleep", stop_after_failed_poll)

    with pytest.raises(StopPolling):
        anyio.run(reminders.schedule_reminders, factory)

    assert logged == ["Competency expiry reminder job failed"]
