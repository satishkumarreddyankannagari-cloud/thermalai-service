"""Tenant-scoped search over the OpenSearch index.

Visibility is decided here, from the live database, on every request: the
index stores customer/site/assignee ids and this service adds the matching
filters, mirroring the rules of the Tickets, Reports and Assets lists.
"""
from uuid import UUID

from sqlalchemy.orm import Session

from app.common.utils import normalize_name
from app.core.access import (
    allowed_client_ids,
    allowed_site_ids,
    can_view_all,
    has_permission,
    is_data_unrestricted,
)
from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.search.client import SearchClient, SearchUnavailable
from app.modules.search.documents import ASSET, ENTITY_TYPES, REPORT, TICKET
from app.modules.search.schemas import FacetBucket, SearchFacets, SearchHit, SearchResponse
from app.modules.tickets.report_lifecycle_service import REPORT_SHARED_STATUSES
from app.modules.users.models import User

TYPE_LABELS = {TICKET: "Tickets", REPORT: "Reports", ASSET: "Assets"}
# Same permission as the Assets list page.
ASSET_PERMISSION = "ASSETS_LIST_VIEW"
# Reports: same rules as GET /api/inspections/admin/reports (report_status=ALL)
# and GET /api/inspections/customer/reports.
ADMIN_REPORTS_PERMISSION = "INSPECTIONS_ADMIN_REPORTS_LIST_VIEW"
ADMIN_REPORTS_ANY_OF = ("INSPECTIONS_ADMIN_REVIEW", "TICKETS_VIEW_ALL", "REPORTS_VIEW")
CUSTOMER_REPORTS_PERMISSION = "INSPECTIONS_CUSTOMER_REPORTS_VIEW"
ADMIN_REPORT_STATUSES = (  # InspectionService._WORKBENCH_STATUSES
    "ANALYSIS_COMPLETED", "ANALYSIS_COMPLETE", "DRAFT", "PENDING_ADMIN_REVIEW",
    "APPROVED", "REJECTED", "COMPLETED", "SUBMITTED",
)
APPROVED = "APPROVED"
MIN_QUERY, MAX_QUERY = 2, 100
MAX_WINDOW = 10_000  # OpenSearch default index.max_result_window
FACET_SIZE = 20
SOURCE_FIELDS = ["type", "entity_id", "title", "reference", "subtitle", "status",
                 "client_id", "client_name", "site_id", "site_name"]

UNAVAILABLE = "Search is temporarily unavailable. Please try again shortly."


def _term(field: str, value) -> dict:
    return {"term": {field: str(value)}}


def _terms(field: str, values) -> dict:
    return {"terms": {field: sorted(str(v) for v in values)}}


class SearchService:
    def __init__(self, db: Session, user: User, client: SearchClient | None = None):
        self.db = db
        self.user = user
        self.client = client
        self._unrestricted: bool | None = None
        self._clients: set[UUID] | None = None
        self._sites: set[UUID] | None = None

    # ── who can see what ────────────────────────────────────────────────
    @property
    def unrestricted(self) -> bool:
        if self._unrestricted is None:
            self._unrestricted = is_data_unrestricted(self.db, self.user)
        return self._unrestricted

    @property
    def clients(self) -> set[UUID]:
        if self._clients is None:
            self._clients = allowed_client_ids(self.db, self.user)
        return self._clients

    @property
    def sites(self) -> set[UUID]:
        if self._sites is None:
            self._sites = {sid for cid in self.clients for sid in allowed_site_ids(self.db, self.user, cid)}
        return self._sites

    def _scope(self, by_client: bool) -> list[dict] | None:
        """Customer/site restriction; None means the user sees nothing."""
        if self.unrestricted:
            return []
        ids = self.clients if by_client else self.sites
        return [_terms("client_id" if by_client else "site_id", ids)] if ids else None

    def _ticket_rule(self) -> list[dict] | None:
        user, db = self.user, self.db
        if has_permission(db, user, "TICKETS_VIEW_ALL"):
            # Same branches as TicketService.get_tickets.
            if can_view_all(db, user, "tickets"):
                extra = []
            elif has_permission(db, user, "TICKETS_STATUS") or has_permission(db, user, "TICKETS_ACCEPT"):
                extra = [_term("assigned_engineer_id", user.id)]
            else:
                extra = [_term("customer_user_id", user.id)]
            scope = self._scope(by_client=False)
            return None if scope is None else scope + extra
        if has_permission(db, user, "MY_TICKETS_VIEW"):
            return [_term("assigned_engineer_id", user.id)]
        return None

    def _is_customer(self) -> bool:
        """Same check as InspectionService._is_customer (role named CUSTOMER)."""
        if not self.user.role_id:
            return False
        from app.modules.roles.repository import RoleRepository
        role = RoleRepository(self.db).get_by_id(self.user.role_id)
        return bool(role and not role.is_deleted and normalize_name(role.name) == "CUSTOMER")

    def _report_rule(self) -> list[dict] | None:
        user, db = self.user, self.db
        options: list[list[dict]] = []
        # Internal review list: every post-analysis stage, within site scope.
        if has_permission(db, user, ADMIN_REPORTS_PERMISSION) and any(
            has_permission(db, user, p) for p in ADMIN_REPORTS_ANY_OF
        ):
            scope = self._scope(by_client=False)
            if scope is not None:
                options.append(scope + [_terms("status", ADMIN_REPORT_STATUSES)])
        # "My Reports": approved only; customers also need the report shared.
        # For non-customers the review list above already covers approved reports.
        is_customer = self._is_customer()
        if has_permission(db, user, CUSTOMER_REPORTS_PERMISSION) and (is_customer or not options):
            scope = self._scope(by_client=False)
            rule = None if scope is None else scope + [_term("status", APPROVED)]
            if rule is not None and is_customer:
                rule = (rule + [_terms("client_id", self.clients),
                                _terms("ticket_status", REPORT_SHARED_STATUSES)]
                        if self.clients else None)
            if rule is not None:
                options.append(rule)
        if not options:
            return None
        if len(options) == 1:
            return options[0]
        return [{"bool": {"should": [{"bool": {"filter": o}} for o in options],
                          "minimum_should_match": 1}}]

    def visibility(self) -> dict[str, list[dict]]:
        """{type: extra filters} for every type this user may search."""
        rules: dict[str, list[dict]] = {}
        ticket = self._ticket_rule()
        if ticket is not None:
            rules[TICKET] = ticket
        report = self._report_rule()
        if report is not None:
            rules[REPORT] = report
        if has_permission(self.db, self.user, ASSET_PERMISSION):
            scope = self._scope(by_client=False)
            if scope is not None:
                rules[ASSET] = scope
        return {t: rules[t] for t in ENTITY_TYPES if t in rules}

    # ── query building ──────────────────────────────────────────────────
    @staticmethod
    def text_query(q: str) -> dict:
        return {"bool": {"should": [
            {"term": {"reference.raw": {"value": q, "boost": 20}}},
            {"multi_match": {
                "query": q, "type": "best_fields", "operator": "and",
                "fields": ["reference^6", "title^4", "client_name^2", "site_name^2", "subtitle", "details"],
                "fuzziness": "AUTO", "prefix_length": 1,
            }},
            {"multi_match": {
                "query": q, "type": "best_fields", "operator": "and",
                "fields": ["reference.auto^3", "title.auto^2", "client_name.auto", "site_name.auto"],
            }},
        ], "minimum_should_match": 1}}

    @staticmethod
    def facet_filters(types, statuses, client_id, site_id) -> dict[str, dict]:
        filters = {}
        if types:
            filters["types"] = _terms("type", types)
        if statuses:
            filters["statuses"] = _terms("status", statuses)
        if client_id:
            filters["customers"] = _term("client_id", client_id)
        if site_id:
            filters["sites"] = _term("site_id", site_id)
        return filters

    def build_body(self, q, visibility, types, statuses, client_id, site_id, page, page_size) -> dict:
        allowed = {"bool": {"should": [
            {"bool": {"filter": [_term("type", entity_type), *rules]}}
            for entity_type, rules in visibility.items()
        ], "minimum_should_match": 1}}
        selected = self.facet_filters(types, statuses, client_id, site_id)

        def others(facet: str) -> dict:
            rest = [f for name, f in selected.items() if name != facet]
            return {"bool": {"filter": rest}} if rest else {"match_all": {}}

        fields = {"types": "type", "statuses": "status", "customers": "client_facet", "sites": "site_facet"}
        return {
            "query": {"bool": {"must": [self.text_query(q)], "filter": [allowed]}},
            # Facet choices narrow the hits but not their own counts.
            "post_filter": {"bool": {"filter": list(selected.values())}},
            "aggs": {
                facet: {"filter": others(facet),
                        "aggs": {"values": {"terms": {"field": field, "size": FACET_SIZE}}}}
                for facet, field in fields.items()
            },
            "from": (page - 1) * page_size,
            "size": page_size,
            "track_total_hits": True,
            "_source": SOURCE_FIELDS,
            "sort": ["_score", {"title.sort": "asc"}],
        }

    # ── response parsing ────────────────────────────────────────────────
    @staticmethod
    def _buckets(aggs: dict, facet: str) -> list[dict]:
        return aggs.get(facet, {}).get("values", {}).get("buckets", [])

    def parse_facets(self, aggs: dict) -> SearchFacets:
        def split(key: str) -> tuple[str, str]:
            value, _, label = key.partition("|")
            return value, label or value

        return SearchFacets(
            types=[FacetBucket(value=b["key"], label=TYPE_LABELS.get(b["key"], b["key"]), count=b["doc_count"])
                   for b in self._buckets(aggs, "types")],
            statuses=[FacetBucket(value=b["key"], label=b["key"], count=b["doc_count"])
                      for b in self._buckets(aggs, "statuses")],
            customers=[FacetBucket(value=split(b["key"])[0], label=split(b["key"])[1], count=b["doc_count"])
                       for b in self._buckets(aggs, "customers")],
            sites=[FacetBucket(value=split(b["key"])[0], label=split(b["key"])[1], count=b["doc_count"])
                   for b in self._buckets(aggs, "sites")],
        )

    @staticmethod
    def parse_hit(hit: dict) -> SearchHit:
        source = hit.get("_source", {})
        return SearchHit(
            type=source["type"], id=source["entity_id"], title=source.get("title") or "",
            reference=source.get("reference") or None, subtitle=source.get("subtitle") or None,
            status=source.get("status"), client_id=source.get("client_id"),
            client_name=source.get("client_name"), site_id=source.get("site_id"),
            site_name=source.get("site_name"),
        )

    # ── entry point ─────────────────────────────────────────────────────
    def search(self, q: str, types: list[str] | None = None, statuses: list[str] | None = None,
               client_id: UUID | None = None, site_id: UUID | None = None,
               page: int = 1, page_size: int = 20) -> SearchResponse:
        if not settings.SEARCH_ENABLED:
            raise AppException("Search is not enabled in this environment.", status_code=503)
        q = " ".join((q or "").split())
        if not MIN_QUERY <= len(q) <= MAX_QUERY:
            raise AppException(f"Search text must be {MIN_QUERY} to {MAX_QUERY} characters.", status_code=422)
        if page * page_size > MAX_WINDOW:
            raise AppException("Refine your search to see more results.", status_code=422)

        statuses = [s.strip() for s in dict.fromkeys(statuses or []) if s and s.strip()]
        if len(statuses) > 20 or any(len(s) > 50 for s in statuses):
            raise AppException("Too many or too long status filters.", status_code=422)

        visibility = self.visibility()
        types = [t for t in dict.fromkeys(types or []) if t in visibility]
        empty = SearchResponse(query=q, items=[], total=0, page=page, page_size=page_size,
                               facets=SearchFacets(), searchable_types=list(visibility))
        if not visibility:
            return empty

        body = self.build_body(q, visibility, types, statuses, client_id, site_id, page, page_size)
        try:
            result = (self.client or SearchClient()).search(body)
        except SearchUnavailable as exc:
            raise AppException(UNAVAILABLE, status_code=503) from exc

        hits = result.get("hits", {})
        total = hits.get("total", {})
        return SearchResponse(
            query=q,
            items=[self.parse_hit(hit) for hit in hits.get("hits", [])],
            total=total.get("value", 0) if isinstance(total, dict) else int(total or 0),
            page=page,
            page_size=page_size,
            facets=self.parse_facets(result.get("aggregations", {})),
            searchable_types=list(visibility),
        )
