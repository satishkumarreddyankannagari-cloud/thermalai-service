from datetime import date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.modules.competencies import eligibility
from app.modules.competencies.models import (
    ProfessionalProfileCertificate,
    UserProfessionalProfile,
    UserProfessionalProfileApplicationType,
)
from app.modules.configuration.models import DropdownOption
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


def _profile(
    *,
    status="VERIFIED",
    certification_name="Safety",
    expiry_date=None,
    certification_level=None,
):
    profile = SimpleNamespace(
        id=uuid4(),
        verification_status=status,
        certification_name=certification_name,
        certification_level=certification_level,
        expiry_date=expiry_date,
        certificates=[],
    )
    if expiry_date is not None:
        profile.certificates = [SimpleNamespace(expiry_date=expiry_date)]
    return profile


def test_empty_profiles_report_missing_competency():
    check = eligibility.evaluate_profiles([], ["Solar"])

    assert check.status == eligibility.MISSING
    assert check.eligible is False
    assert check.application_types == []


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (["PENDING"], eligibility.PENDING),
        (["DRAFT", "REJECTED"], eligibility.NOT_VERIFIED),
    ],
)
def test_unverified_profiles_report_their_review_state(statuses, expected):
    profiles = [(_profile(status=status), "Solar") for status in statuses]

    check = eligibility.evaluate_profiles(profiles, ["Solar"])

    assert check.status == expected
    assert check.eligible is False


def test_verified_profile_without_certificate_is_ineligible():
    check = eligibility.evaluate_profiles(
        [(_profile(certification_name="  "), "Solar")],
        ["Solar"],
    )

    assert check.status == eligibility.NO_CERTIFICATE
    assert check.eligible is False


def test_verified_profile_must_cover_every_required_application_type():
    check = eligibility.evaluate_profiles(
        [(_profile(), "Solar")],
        ["Solar", "Wind"],
    )

    assert check.status == eligibility.NOT_COVERED
    assert check.label == "No verified competency for Wind"
    assert check.application_types == ["Solar"]


def test_expired_certificate_is_blocked_for_matching_application_type(monkeypatch):
    monkeypatch.setattr(
        eligibility, "utc_now", lambda: datetime(2026, 1, 1, 23, 59)
    )

    check = eligibility.evaluate_profiles(
        [
            (
                _profile(expiry_date=date(2025, 12, 31)),
                "Solar",
            )
        ],
        ["Solar"],
    )

    assert check.status == eligibility.EXPIRED
    assert check.label == "Competency expired for Solar"
    assert check.application_types == []


@pytest.mark.parametrize("expiry", [None, date(2026, 1, 1)])
def test_expiry_is_inclusive_and_missing_expiry_remains_valid(
    monkeypatch, expiry
):
    monkeypatch.setattr(
        eligibility, "utc_now", lambda: datetime(2026, 1, 1, 23, 59)
    )

    check = eligibility.evaluate_profiles(
        [
            (
                _profile(
                    expiry_date=expiry,
                    certification_level="Level 2",
                ),
                "  SOLAR ",
            )
        ],
        ["solar"],
    )

    assert check.status == eligibility.ELIGIBLE
    assert check.eligible is True
    assert check.application_types == ["  SOLAR "]
    assert check.certification_level == "Level 2"


def test_skip_expiry_check_preserves_matching_verified_profile(monkeypatch):
    monkeypatch.setattr(
        eligibility,
        "utc_now",
        lambda: pytest.fail("utc_now must not be read when expiry is disabled"),
    )

    check = eligibility.evaluate_profiles(
        [
            (
                _profile(expiry_date=date(2020, 1, 1)),
                "Solar",
            )
        ],
        ["Solar"],
        check_expiry=False,
    )

    assert check.status == eligibility.ELIGIBLE
    assert check.eligible is True


def test_empty_user_list_does_not_query_database():
    assert eligibility.get_competency_checks(object(), [], None) == {}


def test_get_competency_checks_matches_any_multiselect_skill_and_missing_user(
    db, monkeypatch
):
    monkeypatch.setattr(
        eligibility, "utc_now", lambda: datetime(2026, 1, 1, 23, 59)
    )
    role = Role(
        id=uuid4(),
        parent_id=None,
        name="SITE_ENGINEER",
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
        is_deleted=False,
    )
    solar = DropdownOption(
        id=uuid4(),
        dropdown_key="application_type",
        value="Solar",
        description="Solar systems",
        sort_order=1,
        is_active=True,
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
    )
    motor = DropdownOption(
        id=uuid4(),
        dropdown_key="application_type",
        value="Motor",
        description="Motors",
        sort_order=2,
        is_active=True,
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
    )
    user = User(
        id=uuid4(),
        first_name="Sam",
        last_name="Engineer",
        email="sam@example.com",
        password_hash="not-used",
        country_code="+1",
        phone="1234567890",
        country="US",
        city="Austin",
        timezone="UTC",
        role_id=role.id,
        created_at=datetime(2026, 1, 1),
        is_active=True,
        is_deleted=False,
    )
    profile = UserProfessionalProfile(
        id=uuid4(),
        user_id=user.id,
        application_type_id=solar.id,
        certification_name="Safety",
        certification_level="Level 2",
        verification_status="VERIFIED",
        created_at=datetime(2026, 1, 1),
    )
    link = UserProfessionalProfileApplicationType(
        id=uuid4(),
        profile_id=profile.id,
        application_type_id=motor.id,
        created_at=datetime(2026, 1, 1),
    )
    certificate = ProfessionalProfileCertificate(
        id=uuid4(),
        profile_id=profile.id,
        sort_order=1,
        certification_name="Safety",
        expiry_date=None,
        created_at=datetime(2026, 1, 1),
    )
    db.add_all([role, solar, motor, user, profile, link, certificate])
    db.flush()

    checks = eligibility.get_competency_checks(
        db, [user.id, uuid4()], [" motor ", ""]
    )

    assert checks[user.id].status == eligibility.ELIGIBLE
    assert checks[user.id].application_types == ["Motor"]
    assert checks[user.id].certification_level == "Level 2"
    missing = next(check for user_id, check in checks.items() if user_id != user.id)
    assert missing.status == eligibility.MISSING


def test_get_competency_checks_returns_missing_for_user_without_profile(db):
    user_id = uuid4()

    checks = eligibility.get_competency_checks(db, [user_id], [" "])

    assert checks[user_id].status == eligibility.MISSING
    assert checks[user_id].eligible is False
