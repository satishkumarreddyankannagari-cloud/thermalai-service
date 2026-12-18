"""
ST-056 / ST-057 / AUTH-10 - Site Engineer competency eligibility.

Single source of truth for "may this engineer be assigned this ticket?".
Used by:
    * TicketService.assign_site_engineer / reassign_site_engineer (hard block)
    * AssigneeSuggestionService (filter + scoring + picker list)

Rules
-----
An engineer is ELIGIBLE for a ticket only when:
    1. a professional profile exists,
    2. the profile has been VERIFIED by an Admin, and
    3. the verified profile's application type matches the ticket's
       application type(s). Ticket application types are stored as option
       *names* (DropdownOption.value), so they are compared
       case-insensitively with the profile's application type name.
       A ticket without application types only needs a verified profile, and
    4. the profile has at least one certificate. An engineer who answered
       "No" to "Do you have a certificate?" cannot get tickets.

Certificates without expiry dates remain valid. Expiry dates are inclusive (UTC).

Read-only: nothing here writes to the database.
"""

from dataclasses import dataclass, field
from uuid import UUID

from app.common.utils import utc_now
from app.modules.competencies.models import (
    UserProfessionalProfile,
    UserProfessionalProfileApplicationType,
)
from app.modules.configuration.models import DropdownOption
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

# Status codes returned to the UI
EXPIRED = "EXPIRED"
ELIGIBLE = "ELIGIBLE"
NOT_COVERED = "NOT_COVERED"           # verified, but for another application type
NO_CERTIFICATE = "NO_CERTIFICATE"     # verified, but has no certificate
PENDING = "PENDING"                   # submitted, awaiting Admin verification
NOT_VERIFIED = "NOT_VERIFIED"         # draft or rejected
MISSING = "MISSING"                   # no professional profile at all


def _norm(value: str | None) -> str:
    return " ".join((value or "").strip().lower().split())


@dataclass
class CompetencyCheck:
    status: str
    label: str
    eligible: bool
    application_types: list[str] = field(default_factory=list)
    certification_level: str | None = None


def _ticket_app_types(application_types: list[str] | None) -> list[str]:
    return [
        t.strip()
        for t in (application_types or [])
        if t and t.strip()
    ]


def get_competency_checks(
    db: Session,
    user_ids: list[UUID],
    ticket_application_types: list[str] | None,
) -> dict[UUID, CompetencyCheck]:
    """Return a CompetencyCheck for every user id passed in."""

    if not user_ids:
        return {}

    required = _ticket_app_types(ticket_application_types)

    rows = db.execute(
        select(
            UserProfessionalProfile,
            DropdownOption.value,
        )
        .options(selectinload(UserProfessionalProfile.certificates))
        .outerjoin(
            DropdownOption,
            DropdownOption.id == UserProfessionalProfile.application_type_id,
        )
        .where(UserProfessionalProfile.user_id.in_(user_ids))
    ).all()

    # Multi-select skills: every application type selected on a profile.
    # Profiles saved before multi-select have no link rows and keep using
    # their single application_type_id (the outer join above).
    profile_ids = [profile.id for profile, _ in rows]
    skill_names: dict[UUID, list[str | None]] = {}
    if profile_ids:
        for profile_id, name in db.execute(
            select(
                UserProfessionalProfileApplicationType.profile_id,
                DropdownOption.value,
            )
            .outerjoin(
                DropdownOption,
                DropdownOption.id
                == UserProfessionalProfileApplicationType.application_type_id,
            )
            .where(
                UserProfessionalProfileApplicationType.profile_id.in_(
                    profile_ids
                )
            )
        ).all():
            skill_names.setdefault(profile_id, []).append(name)

    profiles_by_user: dict[UUID, list[tuple[UserProfessionalProfile, str | None]]] = {}
    for profile, app_type_name in rows:
        # One entry per skill, so a ticket matches if its application
        # type is ANY of the engineer's verified skills.
        for name in skill_names.get(profile.id) or [app_type_name]:
            profiles_by_user.setdefault(profile.user_id, []).append(
                (profile, name)
            )

    return {
        user_id: evaluate_profiles(profiles_by_user.get(user_id, []), required)
        for user_id in user_ids
    }


def evaluate_profiles(
    profiles: list[tuple[UserProfessionalProfile, str | None]],
    required: list[str],
    *,
    check_expiry: bool = True,
) -> CompetencyCheck:
    """Apply the eligibility conditions to one engineer's profiles."""

    # Condition 1: a professional profile exists.
    if not profiles:
        return CompetencyCheck(
            status=MISSING,
            label="No professional competency on record",
            eligible=False,
        )

    # Condition 2: verified by an Admin.
    verified = [
        (p, name) for p, name in profiles
        if p.verification_status == "VERIFIED"
    ]

    if not verified:
        statuses = {p.verification_status for p, _ in profiles}
        if "PENDING" in statuses:
            return CompetencyCheck(
                status=PENDING,
                label="Competency pending Admin verification",
                eligible=False,
            )
        return CompetencyCheck(
            status=NOT_VERIFIED,
            label="Competency not verified by Admin",
            eligible=False,
        )

    # Condition 4: has a certificate. The profile row mirrors the first
    # certificate, so its name is empty only when there is none.
    verified = [
        (p, name) for p, name in verified
        if (p.certification_name or "").strip()
    ]
    if not verified:
        return CompetencyCheck(
            status=NO_CERTIFICATE,
            label="No certificate on record",
            eligible=False,
        )

    verified_names = sorted({name for _, name in verified if name})
    covered = {_norm(name) for name in verified_names}

    # Condition 3: application type matches the ticket.
    missing = [t for t in required if _norm(t) not in covered]
    if missing:
        return CompetencyCheck(
            status=NOT_COVERED,
            label=f"No verified competency for {', '.join(missing)}",
            eligible=False,
            application_types=verified_names,
        )

    valid = verified

    if check_expiry:
        today = utc_now().date()
        valid = [
            (p, name) for p, name in verified
            if any(
                cert.expiry_date is None or cert.expiry_date >= today
                for cert in p.certificates or [p]
            )
        ]
        verified_names = sorted({
            name for _, name in valid if name
        })
        covered = {_norm(name) for name in verified_names}
        expired = [
            t for t in required
            if _norm(t) not in covered
        ]
        if not valid or expired:
            return CompetencyCheck(
                status=EXPIRED,
                label=(
                    "Competency expired"
                    + (
                        f" for {', '.join(expired)}"
                        if expired else ""
                    )
                ),
                eligible=False,
                application_types=verified_names,
            )

    level = next(
        (p.certification_level for p, _ in valid if p.certification_level),
        None,
    )

    return CompetencyCheck(
        status=ELIGIBLE,
        label=(
            "Competency verified"
            + (f" ({', '.join(verified_names)})" if verified_names else "")
        ),
        eligible=True,
        application_types=verified_names,
        certification_level=level,
    )
