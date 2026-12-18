"""Turn tickets, reports and assets into OpenSearch documents (ST-176).

One builder is shared by the outbox worker and the full reindex, so both
always produce identical documents. A record that is deleted, or whose
customer/site/ticket is deleted, maps to None, meaning "remove from the index".

A report is an inspection (one asset inspected on one ticket). Customers and
sites are not indexed; they are only watched so that renaming or deleting
one refreshes the tickets, reports and assets that show its name.
"""
from collections.abc import Iterable, Iterator
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.assets.models import Asset
from app.modules.clients.models import Client
from app.modules.inspections.models import Inspection
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket

# Searchable record types.
TICKET, REPORT, ASSET = "ticket", "report", "asset"
ENTITY_TYPES = (TICKET, REPORT, ASSET)
MODEL_BY_TYPE = {TICKET: Ticket, REPORT: Inspection, ASSET: Asset}
# Watched only (not searchable): their changes cascade to the types above.
CUSTOMER, SITE = "customer", "site"
QUERY_CHUNK = 500


def doc_id(entity_type: str, entity_id: UUID) -> str:
    return f"{entity_type}:{entity_id}"


def _join(*parts) -> str:
    return " · ".join(str(p).strip() for p in parts if p is not None and str(p).strip())


def _text(*parts) -> str:
    return " ".join(str(p).strip() for p in parts if p is not None and str(p).strip())


def _facet(entity_id, name) -> str | None:
    return f"{entity_id}|{name}" if entity_id is not None else None


def _stamp(*values: datetime | None) -> str | None:
    present = [v for v in values if v is not None]
    return max(present).isoformat() if present else None


def _chunks(ids: Iterable[UUID]) -> Iterator[list[UUID]]:
    ids = list(dict.fromkeys(ids))
    for start in range(0, len(ids), QUERY_CHUNK):
        yield ids[start:start + QUERY_CHUNK]


def _base(entity_type, entity_id, title, reference, subtitle, details, status, client, site):
    return {
        "type": entity_type,
        "entity_id": str(entity_id),
        "title": title or "",
        "reference": reference or "",
        "subtitle": subtitle or "",
        "details": details or "",
        "status": status or None,
        "client_id": str(client.id) if client else None,
        "client_name": client.name if client else None,
        "client_facet": _facet(client.id, client.name) if client else None,
        "site_id": str(site.id) if site else None,
        "site_name": site.name if site else None,
        "site_facet": _facet(site.id, site.name) if site else None,
        "customer_user_id": None,
        "assigned_engineer_id": None,
        "ticket_status": None,
    }


def _asset_docs(db: Session, ids: list[UUID]) -> dict[UUID, dict]:
    rows = db.execute(
        select(Asset, Site, Client)
        .join(Site, Site.id == Asset.site_id)
        .join(Client, Client.id == Site.client_id)
        .where(Asset.id.in_(ids), Asset.is_deleted.is_(False),
               Site.is_deleted.is_(False), Client.is_deleted.is_(False))
    )
    docs = {}
    for asset, site, client in rows:
        doc = _base(ASSET, asset.id, asset.name, asset.code,
                    _join(asset.code, asset.asset_type, site.name),
                    _text(asset.asset_type, asset.equipment_category, asset.area,
                          asset.manufacturer, asset.model, asset.criticality, asset.description),
                    "Active" if asset.is_active else "Inactive", client, site)
        doc["updated_at"] = _stamp(asset.updated_at, asset.created_at)
        docs[asset.id] = doc
    return docs


def _ticket_docs(db: Session, ids: list[UUID]) -> dict[UUID, dict]:
    rows = db.execute(
        select(Ticket, Site, Client)
        .join(Client, Client.id == Ticket.client_id)
        .join(Site, Site.id == Ticket.site_id)
        .where(Ticket.id.in_(ids), Ticket.is_deleted.is_(False),
               Site.is_deleted.is_(False), Client.is_deleted.is_(False))
    )
    docs = {}
    for ticket, site, client in rows:
        doc = _base(TICKET, ticket.id, ticket.title, ticket.ticket_number,
                    _join(ticket.ticket_number, client.name, site.name),
                    _text(ticket.priority, ticket.scope_note),
                    ticket.status, client, site)
        doc["customer_user_id"] = str(ticket.customer_user_id) if ticket.customer_user_id else None
        doc["assigned_engineer_id"] = (
            str(ticket.assigned_site_engineer_id) if ticket.assigned_site_engineer_id else None
        )
        doc["updated_at"] = _stamp(ticket.updated_at, ticket.created_at)
        docs[ticket.id] = doc
    return docs


def _report_docs(db: Session, ids: list[UUID]) -> dict[UUID, dict]:
    # Plain columns only: report_details is a large JSON column.
    rows = db.execute(
        select(
            Inspection.id, Inspection.inspection_number, Inspection.application_type,
            Inspection.status, Inspection.created_at, Inspection.updated_at,
            Asset.name.label("asset_name"), Asset.code.label("asset_code"),
            Ticket, Site, Client,
        )
        .join(Ticket, Ticket.id == Inspection.ticket_id)
        .join(Client, Client.id == Ticket.client_id)
        .join(Site, Site.id == Ticket.site_id)
        .outerjoin(Asset, Asset.id == Inspection.asset_id)
        .where(Inspection.id.in_(ids), Inspection.is_deleted.is_(False),
               Ticket.is_deleted.is_(False), Site.is_deleted.is_(False),
               Client.is_deleted.is_(False))
    )
    docs = {}
    for row in rows:
        ticket, site, client = row.Ticket, row.Site, row.Client
        doc = _base(REPORT, row.id, row.asset_name or row.inspection_number, row.inspection_number,
                    _join(row.inspection_number, ticket.ticket_number, row.application_type),
                    _text(row.application_type, row.asset_code, ticket.ticket_number, ticket.title),
                    row.status, client, site)
        doc["customer_user_id"] = str(ticket.customer_user_id) if ticket.customer_user_id else None
        doc["assigned_engineer_id"] = (
            str(ticket.assigned_site_engineer_id) if ticket.assigned_site_engineer_id else None
        )
        # Customers only see a report once its ticket is shared (REPORT_SHARED etc.).
        doc["ticket_status"] = ticket.status
        doc["updated_at"] = _stamp(row.updated_at, row.created_at)
        docs[row.id] = doc
    return docs


BUILDERS = {TICKET: _ticket_docs, REPORT: _report_docs, ASSET: _asset_docs}


def build_documents(db: Session, entity_type: str, ids: Iterable[UUID]) -> dict[UUID, dict | None]:
    """Return {entity_id: document or None (remove from index)} for every id."""
    result: dict[UUID, dict | None] = {}
    for chunk in _chunks(ids):
        found = BUILDERS[entity_type](db, chunk)
        for entity_id in chunk:
            result[entity_id] = found.get(entity_id)
    return result


def _reports_of(db: Session, column, ids: Iterable[UUID]) -> set[UUID]:
    found: set[UUID] = set()
    for chunk in _chunks(ids):
        found |= set(db.scalars(select(Inspection.id).where(column.in_(chunk))))
    return found


def dependents(db: Session, entity_type: str, ids: Iterable[UUID]) -> dict[str, set[UUID]]:
    """Documents that show this record's name, status or visibility.

    customer → its tickets, reports, assets; site → same; ticket → its
    reports; asset → its reports.
    """
    out: dict[str, set[UUID]] = {TICKET: set(), REPORT: set(), ASSET: set()}
    for chunk in _chunks(ids):
        if entity_type == TICKET:
            out[REPORT] |= _reports_of(db, Inspection.ticket_id, chunk)
            continue
        if entity_type == ASSET:
            out[REPORT] |= _reports_of(db, Inspection.asset_id, chunk)
            continue
        if entity_type == CUSTOMER:
            site_ids = set(db.scalars(select(Site.id).where(Site.client_id.in_(chunk))))
            ticket_ids = set(db.scalars(select(Ticket.id).where(Ticket.client_id.in_(chunk))))
        elif entity_type == SITE:
            site_ids = set(chunk)
            ticket_ids = set(db.scalars(select(Ticket.id).where(Ticket.site_id.in_(chunk))))
        else:
            continue
        out[TICKET] |= ticket_ids
        out[REPORT] |= _reports_of(db, Inspection.ticket_id, ticket_ids)
        for site_chunk in _chunks(site_ids):
            out[ASSET] |= set(db.scalars(select(Asset.id).where(Asset.site_id.in_(site_chunk))))
    return out


def all_ids(db: Session, entity_type: str, batch_size: int = QUERY_CHUNK) -> Iterator[list[UUID]]:
    """Every id of a type in batches (deleted ones included, so the index drops them)."""
    model = MODEL_BY_TYPE[entity_type]
    last = None
    while True:
        query = select(model.id).order_by(model.id).limit(batch_size)
        if last is not None:
            query = query.where(model.id > last)
        batch = list(db.scalars(query))
        if not batch:
            return
        yield batch
        last = batch[-1]
