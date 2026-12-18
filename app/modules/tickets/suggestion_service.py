"""
ST-056 / ST-057 - Assignee picker and suggested assignees.

Rule-based and deterministic on purpose (no LLM): every reason shown to the
admin is a real fact read from the database, so it can be trusted and tested.

Eligibility (hard filter, AUTH-10 / ST-056):
    Only active Site/Field Engineers with an Admin-VERIFIED professional
    competency covering the ticket's application type(s) are eligible. Ineligible engineers are never suggested; the picker lists them
    separately with the reason so the Admin understands why they are hidden.
    The ticket's current assignee is excluded (used for reassignment).

Scoring (0-100) for eligible engineers (ST-057):
    territory  : 40 pts  same city
                 25 pts  same state (different city)
                  0 pts  different state / unknown
    competency : 30 pts  verified competency covers every required application
                         type with a valid certificate.
    workload   : 30 pts  scaled down linearly as open tickets approach
                         MAX_OPEN_TICKETS (0 open = 30, >= MAX = 0)

This module only READS data. It never assigns anything; the admin still
picks the engineer and the /assign or /reassign endpoint does the work.
"""

import logging
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import AppException
from app.modules.competencies.eligibility import (
    CompetencyCheck,
    get_competency_checks,
)
from app.modules.roles.models import Role
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket
from app.modules.tickets.report_lifecycle_service import (
    REPORT_SHARED_STATUSES,
)
from app.modules.tickets.suggestion_schemas import (
    AssigneeCandidate,
    AssigneeCandidatesResponse,
    AssigneeSuggestion,
    AssigneeSuggestionReason,
    AssigneeSuggestionsResponse,
)
from app.modules.users.models import User

logger = logging.getLogger(__name__)

TERRITORY_CITY_POINTS = 40
TERRITORY_STATE_POINTS = 25
COMPETENCY_VALID_POINTS = 30
WORKLOAD_MAX_POINTS = 30
MAX_OPEN_TICKETS = 8  # at or above this an engineer gets 0 workload points

# Tickets in these statuses no longer count as an engineer's open workload.
_NOT_OPEN_STATUSES = {
    "CANCELLED",
    "APPROVED",
    "CLOSED",
    *(s.strip().upper() for s in REPORT_SHARED_STATUSES),
}


def _norm(value: str | None) -> str:
    return " ".join((value or "").strip().lower().split())


@dataclass
class _Evaluated:
    engineer: User
    open_count: int
    check: CompetencyCheck


class AssigneeSuggestionService:
    def __init__(self, db: Session):
        self.db = db

    # ------------------------------------------------------------------
    # data access (read-only)
    # ------------------------------------------------------------------
    def _get_ticket(self, ticket_id: UUID) -> Ticket:
        ticket = self.db.scalar(
            select(Ticket).where(
                Ticket.id == ticket_id,
                Ticket.is_deleted.is_(False),
            )
        )
        if not ticket:
            raise AppException(message="Ticket not found", status_code=404)
        return ticket

    def _get_site(self, site_id: UUID) -> Site | None:
        return self.db.scalar(
            select(Site).where(
                Site.id == site_id,
                Site.is_deleted.is_(False),
            )
        )

    def _get_engineers(self) -> list[User]:
        # Same role rule the existing assign flow uses
        # (TicketRepository.get_site_engineer_by_id); inactive engineers
        # cannot take work, so they are never offered.
        return list(
            self.db.scalars(
                select(User)
                .join(Role, Role.id == User.role_id)
                .where(
                    User.is_deleted.is_(False),
                    User.is_active.is_(True),
                    Role.is_deleted.is_(False),
                    func.replace(func.upper(Role.name), " ", "_").in_(
                        ("SITE_ENGINEER", "FIELD_ENGINEER")
                    ),
                )
            ).all()
        )

    def _open_ticket_counts(self, engineer_ids: list[UUID]) -> dict[UUID, int]:
        if not engineer_ids:
            return {}
        rows = self.db.execute(
            select(Ticket.assigned_site_engineer_id, func.count(Ticket.id))
            .where(
                Ticket.assigned_site_engineer_id.in_(engineer_ids),
                Ticket.is_deleted.is_(False),
                func.upper(Ticket.status).not_in(_NOT_OPEN_STATUSES),
            )
            .group_by(Ticket.assigned_site_engineer_id)
        ).all()
        return {engineer_id: count for engineer_id, count in rows}

    def _evaluate(self, ticket: Ticket) -> list[_Evaluated]:
        engineers = [
            engineer
            for engineer in self._get_engineers()
            # Reassignment: never offer the engineer who already has it.
            if engineer.id != ticket.assigned_site_engineer_id
        ]
        ids = [engineer.id for engineer in engineers]
        counts = self._open_ticket_counts(ids)
        checks = get_competency_checks(
            self.db,
            ids,
            ticket.application_types,
        )
        return [
            _Evaluated(
                engineer=engineer,
                open_count=counts.get(engineer.id, 0),
                check=checks[engineer.id],
            )
            for engineer in engineers
        ]

    # ------------------------------------------------------------------
    # scoring
    # ------------------------------------------------------------------
    @staticmethod
    def _territory(
        site: Site | None, engineer: User
    ) -> tuple[int, AssigneeSuggestionReason]:
        site_city = _norm(site.city if site else None)
        site_state = _norm(site.state if site else None)

        if not site_city and not site_state:
            return 0, AssigneeSuggestionReason(
                code="territory",
                label="Site location not set, territory not compared",
                level="neutral",
            )

        if site_city and _norm(engineer.city) == site_city:
            return TERRITORY_CITY_POINTS, AssigneeSuggestionReason(
                code="territory",
                label=f"Territory match: same city ({engineer.city})",
                level="positive",
            )

        if site_state and _norm(engineer.state) == site_state:
            return TERRITORY_STATE_POINTS, AssigneeSuggestionReason(
                code="territory",
                label=f"Territory match: same state ({engineer.state})",
                level="positive",
            )

        where = ", ".join(p for p in (engineer.city, engineer.state) if p)
        return 0, AssigneeSuggestionReason(
            code="territory",
            label=f"Different territory ({where or 'unknown'})",
            level="warning",
        )

    @staticmethod
    def _competency(
        check: CompetencyCheck,
    ) -> tuple[int, AssigneeSuggestionReason]:
        # Only eligible engineers reach scoring, so all get full points.
        return COMPETENCY_VALID_POINTS, AssigneeSuggestionReason(
            code="competency",
            label=check.label,
            level="positive",
        )

    @staticmethod
    def _workload(open_count: int) -> tuple[int, AssigneeSuggestionReason]:
        ratio = min(open_count, MAX_OPEN_TICKETS) / MAX_OPEN_TICKETS
        points = round(WORKLOAD_MAX_POINTS * (1 - ratio))

        if open_count == 0:
            label, level = "No open tickets", "positive"
        else:
            noun = "ticket" if open_count == 1 else "tickets"
            label = f"{open_count} open {noun}"
            level = (
                "positive" if open_count <= 2
                else "neutral" if open_count <= 5
                else "warning"
            )
        return points, AssigneeSuggestionReason(
            code="workload", label=label, level=level
        )

    # ------------------------------------------------------------------
    # public
    # ------------------------------------------------------------------
    def suggest(self, ticket_id: UUID, limit: int = 3) -> AssigneeSuggestionsResponse:
        ticket = self._get_ticket(ticket_id)
        site = self._get_site(ticket.site_id)
        evaluated = self._evaluate(ticket)
        eligible = [row for row in evaluated if row.check.eligible]

        scored: list[tuple[int, int, str, _Evaluated, list[AssigneeSuggestionReason]]] = []

        for row in eligible:
            territory_pts, territory_reason = self._territory(site, row.engineer)
            competency_pts, competency_reason = self._competency(row.check)
            workload_pts, workload_reason = self._workload(row.open_count)

            total = territory_pts + competency_pts + workload_pts
            scored.append(
                (
                    total,
                    row.open_count,
                    (row.engineer.name or "").lower(),
                    row,
                    [territory_reason, competency_reason, workload_reason],
                )
            )

        # Highest score first; ties -> fewer open tickets -> name.
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))

        suggestions = [
            AssigneeSuggestion(
                rank=index,
                engineer_id=row.engineer.id,
                name=row.engineer.name,
                email=row.engineer.email,
                city=row.engineer.city,
                state=row.engineer.state,
                open_ticket_count=row.open_count,
                score=total,
                competency_status=row.check.status,
                competency_label=row.check.label,
                reasons=reasons,
            )
            for index, (total, _, _, row, reasons) in enumerate(
                scored[:limit], start=1
            )
        ]

        logger.info(
            "Assignee suggestions | ticket_id=%s | considered=%s | "
            "eligible=%s | returned=%s",
            ticket_id,
            len(evaluated),
            len(eligible),
            len(suggestions),
        )

        return AssigneeSuggestionsResponse(
            ticket_id=ticket.id,
            ticket_number=ticket.ticket_number,
            site_name=site.name if site else None,
            site_city=site.city if site else None,
            site_state=site.state if site else None,
            application_types=list(ticket.application_types or []),
            engineers_considered=len(evaluated),
            engineers_eligible=len(eligible),
            suggestions=suggestions,
        )

    def candidates(self, ticket_id: UUID) -> AssigneeCandidatesResponse:
        """Return only active, Admin-verified Site Engineers."""

        ticket = self._get_ticket(ticket_id)

        engineers = [
            engineer
            for engineer in self._get_verified_site_engineers()
            if engineer.id != ticket.assigned_site_engineer_id
        ]

        engineer_ids = [engineer.id for engineer in engineers]
        counts = self._open_ticket_counts(engineer_ids)
        checks = get_competency_checks(
            self.db,
            engineer_ids,
            ticket.application_types,
        )

        return AssigneeCandidatesResponse(
            ticket_id=ticket.id,
            ticket_number=ticket.ticket_number,
            application_types=list(ticket.application_types or []),
            current_assignee_id=ticket.assigned_site_engineer_id,
            candidates=[
                AssigneeCandidate(
                    engineer_id=engineer.id,
                    name=engineer.name,
                    email=engineer.email,
                    city=engineer.city,
                    state=engineer.state,
                    open_ticket_count=counts.get(engineer.id, 0),
                    eligible=checks[engineer.id].eligible,
                    competency_status=checks[engineer.id].status,
                    competency_label=checks[engineer.id].label,
                    certification_level=checks[engineer.id].certification_level,
                )
                for engineer in engineers
            ],
        )
    def _get_verified_site_engineers(self) -> list[User]:
        from app.modules.competencies.models import UserProfessionalProfile

        verified_profile_exists = (
            select(UserProfessionalProfile.id)
            .where(
                UserProfessionalProfile.user_id == User.id,
                UserProfessionalProfile.verification_status == "VERIFIED",
            )
            .exists()
        )

        statement = (
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(
                User.is_active.is_(True),
                User.is_deleted.is_(False),
                Role.is_deleted.is_(False),
                func.replace(
                    func.upper(func.trim(Role.name)),
                    " ",
                    "_",
                ) == "SITE_ENGINEER",
                verified_profile_exists,
            )
            .order_by(User.first_name.asc(), User.last_name.asc())
        )

        return list(self.db.scalars(statement).all())