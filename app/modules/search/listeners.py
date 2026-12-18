"""Record every ticket/report/asset change in search_outbox.

Customer and site changes are recorded only when they alter what those
documents show (name, deletion, move), so the worker can refresh them.

A single SQLAlchemy after_flush hook covers every write path (create, edit,
status changes, assignments, soft and hard deletes) without touching the
module services. The outbox insert joins the same transaction, so it commits
or rolls back together with the change itself.

Not covered: bulk ``query.update()`` / Core ``update()`` statements, which
bypass the ORM unit of work. Run the reindex script after such bulk jobs.
"""
import logging

from sqlalchemy import event, inspect, insert
from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.core.config import settings
from app.modules.search.documents import ASSET, CUSTOMER, ENTITY_TYPES, REPORT, SITE, TICKET
from app.modules.search.models import SearchOutbox

logger = logging.getLogger(__name__)

TRACKED: dict[str, str] = {
    "Ticket": TICKET,
    "Inspection": REPORT,
    "Asset": ASSET,
    "Client": CUSTOMER,
    "Site": SITE,
}
# Changing these changes what dependent documents show (see documents.dependents).
CASCADE_FIELDS = {
    CUSTOMER: ("name", "is_deleted"),
    SITE: ("name", "is_deleted", "client_id"),
    # Reports copy the ticket's number, title, status, customer/site and assignees.
    TICKET: ("ticket_number", "title", "status", "is_deleted", "client_id", "site_id",
             "customer_user_id", "assigned_site_engineer_id"),
    # Reports show the asset's name and code.
    ASSET: ("name", "code"),
}


def _needs_cascade(entity_type: str, obj, state: str) -> bool:
    fields = CASCADE_FIELDS.get(entity_type)
    if not fields:
        return False
    if state == "deleted":
        return True
    if state == "new":
        return False
    attrs = inspect(obj).attrs
    return any(attrs[field].history.has_changes() for field in fields)


def collect_changes(session: Session) -> dict[tuple[str, object], bool]:
    changes: dict[tuple[str, object], bool] = {}
    groups = (
        ("new", session.new),
        ("dirty", session.dirty),
        ("deleted", session.deleted),
    )
    for state, objects in groups:
        for obj in objects:
            entity_type = TRACKED.get(type(obj).__name__)
            if entity_type is None:
                continue
            if state == "dirty" and not session.is_modified(obj, include_collections=False):
                continue
            entity_id = getattr(obj, "id", None)
            if entity_id is None:
                continue
            cascade = _needs_cascade(entity_type, obj, state)
            if entity_type not in ENTITY_TYPES and not cascade:
                continue  # customer/site change that no document shows
            key = (entity_type, entity_id)
            changes[key] = changes.get(key, False) or cascade
    return changes


def _after_flush(session: Session, _flush_context) -> None:
    if not settings.SEARCH_ENABLED:
        return
    changes = collect_changes(session)
    if not changes:
        return
    now = utc_now()
    rows = [
        {"entity_type": entity_type, "entity_id": entity_id, "cascade": cascade,
         "attempts": 0, "created_at": now}
        for (entity_type, entity_id), cascade in changes.items()
    ]
    try:
        session.connection().execute(insert(SearchOutbox), rows)
    except Exception:  # noqa: BLE001
        # Never fail the user's save because of search bookkeeping;
        # a reindex repairs anything missed here.
        logger.exception("Could not record %d search outbox row(s)", len(rows))


_registered = False


def register_search_listeners() -> None:
    global _registered
    if _registered:
        return
    event.listen(Session, "after_flush", _after_flush)
    _registered = True
