"""
REPT-07 (Option B) - site re-visit after a "recapture" rejection.

A ticket needs a re-visit when ALL of these hold:
  - the ticket is back in SITE_VISIT_SCHEDULED,
  - one of its inspections was rejected for recapture and is waiting for new
    images (inspection status PENDING, report_details.rejection_type ==
    "recapture"),
  - the site visit has not been rescheduled since that rejection.

"Rescheduled since the rejection" is recorded explicitly: TicketService.reschedule
calls mark_revisit_rescheduled(), which stores report_details.revisit_rescheduled_at
(UTC) on the waiting inspections. Comparing schedule dates is not reliable
(the original visit may still be in the future, and schedule timestamps are
saved in each user's local time), so the marker is the source of truth.
A later recapture rejection has a newer rejected_at, so the re-visit is
required again.

While a re-visit is pending:
  - the ticket cannot be moved to SITE_VISITED,
  - new inspection images cannot be uploaded,
  - rescheduling may go past the ticket due date (SLA breach still shows).

No schema change. Kept free of service imports so both tickets and
inspections can use it.
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.modules.inspections.models import Inspection
from app.modules.tickets.models import Ticket

REVISIT_TICKET_STATUS = "SITE_VISIT_SCHEDULED"

REVISIT_REQUIRED_MESSAGE = (
    "Site re-visit required: the report was rejected for recapture. "
    "Reschedule the site visit before continuing."
)


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    # Both timestamps are written with utc_now() (naive UTC).
    return parsed.replace(tzinfo=None)


def _waiting_recapture_inspections(db: Session, ticket_id) -> list[Inspection]:
    inspections = db.scalars(
        select(Inspection).where(
            Inspection.ticket_id == ticket_id,
            Inspection.is_deleted.is_(False),
            Inspection.status == "PENDING",
        )
    ).all()
    return [
        i for i in inspections
        if (i.report_details or {}).get("rejection_type") == "recapture"
        and _parse((i.report_details or {}).get("rejected_at")) is not None
    ]


def has_waiting_recapture(db: Session, ticket: Ticket | None) -> bool:
    """True when the ticket still has a recapture-rejected inspection waiting for new images."""
    if ticket is None:
        return False
    return bool(_waiting_recapture_inspections(db, ticket.id))


def _is_ticket_in_revisit_status(ticket: Ticket | None) -> bool:
    if ticket is None:
        return False
    status = (ticket.status or "").strip().upper().replace(" ", "_")
    return status == REVISIT_TICKET_STATUS


def in_recapture_revisit(db: Session, ticket: Ticket | None) -> bool:
    """
    True for the whole re-visit cycle after a recapture rejection, i.e. until
    the engineer uploads new images (the inspection leaves PENDING).
    Used for the due-date exemption, so the re-visit can be rescheduled more
    than once (revisit_pending() clears after the first reschedule).
    """
    if not _is_ticket_in_revisit_status(ticket):
        return False
    return bool(_waiting_recapture_inspections(db, ticket.id))


def revisit_pending(db: Session, ticket: Ticket | None) -> bool:
    if not _is_ticket_in_revisit_status(ticket):
        return False
    for inspection in _waiting_recapture_inspections(db, ticket.id):
        details = inspection.report_details or {}
        rejected_at = _parse(details.get("rejected_at"))
        rescheduled_at = _parse(details.get("revisit_rescheduled_at"))
        if rescheduled_at is None or rescheduled_at < rejected_at:
            return True
    return False


def mark_revisit_rescheduled(db: Session, ticket: Ticket | None) -> None:
    """Called when the site visit is rescheduled; clears a pending re-visit."""
    if not _is_ticket_in_revisit_status(ticket):
        return
    stamp = utc_now().isoformat()
    for inspection in _waiting_recapture_inspections(db, ticket.id):
        # Reassign (not mutate) so SQLAlchemy detects the JSON change.
        inspection.report_details = {
            **(inspection.report_details or {}),
            "revisit_rescheduled_at": stamp,
        }
