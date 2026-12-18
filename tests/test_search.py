"""ST-176: full-text and faceted search (OpenSearch index updated on change; results tenant-scoped)."""
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.main import app
from app.models.base import Base
from app.modules.assets.models import Asset
from app.modules.clients.models import Client
from app.modules.inspections.models import Inspection
from app.modules.inspections.service import InspectionService
from app.modules.permissions.models import Permission
from app.modules.role_permissions.models import RolePermission
from app.modules.roles.models import Role
from app.modules.search import client as client_module
from app.modules.search.client import SearchClient
from app.modules.search.documents import build_documents, doc_id
from app.modules.search.models import SearchOutbox
from app.modules.search.reindex import reindex
from app.modules.search.service import ADMIN_REPORT_STATUSES, SearchService
from app.modules.search.worker import sync_batch
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket
from app.modules.tickets.report_lifecycle_service import REPORT_SHARED_STATUSES
from app.modules.users.access_scopes import UserAccessScope
from app.modules.users.models import User


class FakeSearchClient(SearchClient):
    """Records bulk actions and search bodies instead of calling OpenSearch."""

    def __init__(self, search_result=None, reject=()):
        super().__init__(http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))),
                         index="test-index")
        self.documents: dict[str, dict] = {}
        self.bulk_calls: list[list] = []
        self.bodies: list[dict] = []
        self.search_result = search_result or {"hits": {"total": {"value": 0}, "hits": []}}
        self.reject = set(reject)

    def ensure_index(self):
        return False

    def delete_index(self):
        self.documents.clear()

    def refresh(self):
        pass

    def count(self):
        return len(self.documents)

    def bulk(self, actions):
        actions = list(actions)
        self.bulk_calls.append(actions)
        failures = {}
        for key, op, document in actions:
            if key in self.reject:
                failures[key] = "mapper_parsing_exception"
            elif op == "index":
                self.documents[key] = document
            else:
                self.documents.pop(key, None)
        return failures

    def search(self, body):
        self.bodies.append(body)
        return self.search_result


class SearchTestBase(unittest.TestCase):
    def setUp(self):
        # Independent of the developer's .env: tests switch search on where needed.
        disabled = patch.object(settings, "SEARCH_ENABLED", False)
        disabled.start()
        self.addCleanup(disabled.stop)
        self.engine = create_engine("sqlite://", poolclass=StaticPool,
                                    connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine, expire_on_commit=False)
        self.now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.admin_role = self.add(Role, id=uuid4(), name="ADMIN", parent_id=None, created_at=self.now,
                                   updated_at=self.now, is_deleted=False)
        self.admin = self.user_record("admin", self.admin_role)
        self.acme = self.client_record("Acme Industries")
        self.zen = self.client_record("Zen Power")
        self.vizag = self.site_record(self.acme, "Vizag Plant")
        self.pune = self.site_record(self.zen, "Pune Works")
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)

    def add(self, model, **values):
        row = model(**values)
        self.db.add(row)
        self.db.flush()
        return row

    def user_record(self, name, role, **extra):
        return self.add(User, first_name=name, last_name="User", email=f"{name}-{uuid4().hex[:6]}@example.test",
                        password_hash="unused", country_code="+91", phone=uuid4().hex[:10], country="IN", city="Test",
                        role_id=role.id, created_at=self.now, is_active=True, is_deleted=False, **extra)

    def client_record(self, name):
        return self.add(Client, name=name, client_code=name[:3].upper() + uuid4().hex[:3], industry="Electrical",
                        service_model="TEST", created_at=self.now, updated_at=self.now)

    def site_record(self, client, name):
        return self.add(Site, client_id=client.id, name=name, code=name[:3].upper(),
                        created_at=self.now, updated_at=self.now)

    def asset_record(self, site, name):
        return self.add(Asset, name=name, code=uuid4().hex[:8], asset_type="Transformer",
                        site_id=site.id, created_at=self.now, updated_at=self.now)

    def ticket_record(self, site, title, customer=None, engineer=None):
        return self.add(Ticket, ticket_number=f"TKT-{uuid4().hex[:4]}",
                        customer_user_id=(customer or self.admin).id, client_id=site.client_id,
                        site_id=site.id, title=title, priority="NORMAL", status="OPEN",
                        assigned_site_engineer_id=engineer.id if engineer else None, created_at=self.now)

    def report_record(self, ticket, asset, status="APPROVED"):
        return self.add(Inspection, inspection_number=f"INS-{uuid4().hex[:4]}", ticket_id=ticket.id,
                        asset_id=asset.id, application_type="Electrical", status=status,
                        created_at=self.now)

    def role_with(self, name, *permissions):
        role = self.add(Role, id=uuid4(), name=name, parent_id=None, created_at=self.now,
                        updated_at=self.now, is_deleted=False)
        for permission_name in permissions:
            permission = self.add(Permission, name=permission_name, created_at=self.now, is_deleted=False)
            self.add(RolePermission, role_id=role.id, permission_id=permission.id)
        return role


class DocumentTests(SearchTestBase):
    def test_documents_carry_names_and_visibility_ids(self):
        engineer = self.user_record("eng", self.admin_role)
        ticket = self.ticket_record(self.vizag, "Transformer hot spot", engineer=engineer)
        asset = self.asset_record(self.vizag, "Main Transformer")
        doc = build_documents(self.db, "ticket", [ticket.id])[ticket.id]
        self.assertEqual(doc["type"], "ticket")
        self.assertEqual(doc["reference"], ticket.ticket_number)
        self.assertEqual(doc["client_name"], "Acme Industries")
        self.assertEqual(doc["site_name"], "Vizag Plant")
        self.assertEqual(doc["site_id"], str(self.vizag.id))
        self.assertEqual(doc["assigned_engineer_id"], str(engineer.id))
        self.assertEqual(doc["customer_user_id"], str(self.admin.id))
        self.assertEqual(doc["site_facet"], f"{self.vizag.id}|Vizag Plant")
        asset_doc = build_documents(self.db, "asset", [asset.id])[asset.id]
        self.assertEqual((asset_doc["title"], asset_doc["status"]), ("Main Transformer", "Active"))

    def test_report_document_shows_asset_ticket_and_share_status(self):
        engineer = self.user_record("eng", self.admin_role)
        ticket = self.ticket_record(self.vizag, "Thermal survey", engineer=engineer)
        asset = self.asset_record(self.vizag, "Main Transformer")
        report = self.report_record(ticket, asset, status="PENDING_ADMIN_REVIEW")
        doc = build_documents(self.db, "report", [report.id])[report.id]
        self.assertEqual(doc["type"], "report")
        self.assertEqual(doc["title"], "Main Transformer")
        self.assertEqual(doc["reference"], report.inspection_number)
        self.assertIn(ticket.ticket_number, doc["subtitle"])
        self.assertIn("Thermal survey", doc["details"])
        self.assertEqual(doc["status"], "PENDING_ADMIN_REVIEW")
        self.assertEqual(doc["ticket_status"], "OPEN")
        self.assertEqual((doc["client_name"], doc["site_id"]), ("Acme Industries", str(self.vizag.id)))
        self.assertEqual(doc["assigned_engineer_id"], str(engineer.id))

    def test_customers_and_sites_are_not_searchable_types(self):
        with self.assertRaises(KeyError):
            build_documents(self.db, "customer", [self.acme.id])
        with self.assertRaises(KeyError):
            build_documents(self.db, "site", [self.vizag.id])

    def test_deleted_records_and_records_under_deleted_parents_are_removed(self):
        asset = self.asset_record(self.vizag, "Pump")
        ticket = self.ticket_record(self.pune, "Visit")
        report = self.report_record(ticket, self.asset_record(self.pune, "Fan"))
        deleted_report = self.report_record(self.ticket_record(self.pune, "Other"), asset)
        deleted_report.is_deleted = True
        ticket.is_deleted = True
        self.vizag.is_deleted = True
        self.db.flush()
        self.assertIsNone(build_documents(self.db, "asset", [asset.id])[asset.id])
        self.assertIsNone(build_documents(self.db, "ticket", [ticket.id])[ticket.id])
        self.assertIsNone(build_documents(self.db, "report", [report.id])[report.id])  # ticket deleted
        self.assertIsNone(build_documents(self.db, "report", [deleted_report.id])[deleted_report.id])
        missing = uuid4()
        self.assertIsNone(build_documents(self.db, "report", [missing])[missing])


class OutboxListenerTests(SearchTestBase):
    def outbox(self):
        return {(row.entity_type, row.entity_id, row.cascade)
                for row in self.db.scalars(select(SearchOutbox))}

    def test_disabled_search_writes_nothing(self):
        with patch.object(settings, "SEARCH_ENABLED", False):
            self.ticket_record(self.vizag, "Quiet")
        self.assertEqual(self.outbox(), set())

    def test_every_save_is_queued_in_the_same_transaction(self):
        with patch.object(settings, "SEARCH_ENABLED", True):
            ticket = self.ticket_record(self.vizag, "New ticket")
            asset = self.asset_record(self.vizag, "Panel")
            report = self.report_record(ticket, asset, status="DRAFT")
            self.db.flush()
            ticket.status = "IN_PROGRESS"  # reports copy the ticket status → cascade
            self.db.flush()
            self.acme.name = "Acme Renamed"
            self.db.flush()
            self.zen.health = 50  # not shown in any document → not queued
            self.db.flush()
        rows = self.outbox()
        self.assertIn(("ticket", ticket.id, True), rows)
        self.assertIn(("asset", asset.id, False), rows)
        self.assertIn(("report", report.id, False), rows)
        self.assertIn(("customer", self.acme.id, True), rows)
        self.assertFalse(any(entity_id == self.zen.id for _type, entity_id, _c in rows))
        self.assertFalse(any(entity_type == "site" for entity_type, _id, _c in rows))  # new site

    def test_rolled_back_change_leaves_no_outbox_row(self):
        self.db.commit()
        with patch.object(settings, "SEARCH_ENABLED", True):
            self.ticket_record(self.vizag, "Abandoned")
            self.db.rollback()
        self.assertEqual(self.outbox(), set())


class WorkerTests(SearchTestBase):
    def queue(self, entity_type, entity_id, cascade=False):
        self.add(SearchOutbox, entity_type=entity_type, entity_id=entity_id, cascade=cascade,
                 attempts=0, created_at=self.now)

    def test_sync_indexes_deletes_and_empties_outbox(self):
        ticket = self.ticket_record(self.vizag, "Hot joint")
        gone = self.ticket_record(self.vizag, "Removed")
        gone.is_deleted = True
        self.queue("ticket", ticket.id)
        self.queue("ticket", ticket.id)  # repeated edit → one write
        self.queue("ticket", gone.id)
        fake = FakeSearchClient()
        fake.documents[doc_id("ticket", gone.id)] = {"stale": True}
        self.assertEqual(sync_batch(self.db, fake), 3)
        self.assertEqual(len(fake.bulk_calls[0]), 2)
        self.assertIn(doc_id("ticket", ticket.id), fake.documents)
        self.assertNotIn(doc_id("ticket", gone.id), fake.documents)
        self.assertEqual(self.db.scalars(select(SearchOutbox)).all(), [])

    def test_customer_rename_refreshes_child_documents(self):
        asset = self.asset_record(self.vizag, "Breaker")
        ticket = self.ticket_record(self.vizag, "Check breaker")
        report = self.report_record(ticket, asset)
        self.acme.name = "Acme Global"
        self.queue("customer", self.acme.id, cascade=True)
        fake = FakeSearchClient()
        self.assertEqual(sync_batch(self.db, fake), 1)
        for key in (doc_id("asset", asset.id), doc_id("ticket", ticket.id), doc_id("report", report.id)):
            self.assertEqual(fake.documents[key]["client_name"], "Acme Global")
        self.assertFalse(any(key.startswith(("customer:", "site:")) for key in fake.documents))
        self.assertEqual(self.db.scalars(select(SearchOutbox)).all(), [])

    def test_ticket_status_change_refreshes_its_reports(self):
        ticket = self.ticket_record(self.vizag, "Survey")
        report = self.report_record(ticket, self.asset_record(self.vizag, "Bus bar"))
        ticket.status = "REPORT_SHARED"
        self.queue("ticket", ticket.id, cascade=True)
        fake = FakeSearchClient()
        sync_batch(self.db, fake)
        self.assertEqual(fake.documents[doc_id("report", report.id)]["ticket_status"], "REPORT_SHARED")

    def test_rejected_document_is_retried_with_error_recorded(self):
        ticket = self.ticket_record(self.vizag, "Bad")
        self.queue("ticket", ticket.id)
        sync_batch(self.db, FakeSearchClient(reject={doc_id("ticket", ticket.id)}))
        row = self.db.scalars(select(SearchOutbox)).one()
        self.assertEqual(row.attempts, 1)
        self.assertIn("mapper_parsing_exception", row.last_error)

    def test_reindex_copies_everything_and_drops_deleted(self):
        a1 = self.asset_record(self.vizag, "A1")
        self.asset_record(self.pune, "A2")
        t1 = self.ticket_record(self.pune, "T1")
        removed = self.ticket_record(self.pune, "Old")
        removed.is_deleted = True
        self.report_record(t1, a1)
        self.db.flush()
        fake = FakeSearchClient()
        summary = reindex(self.db, fake, batch_size=1)
        self.assertEqual(list(summary), ["ticket", "report", "asset"])
        self.assertEqual(summary["ticket"], {"indexed": 1, "removed": 1, "rejected": 0})
        self.assertEqual(summary["report"]["indexed"], 1)
        self.assertEqual(summary["asset"]["indexed"], 2)
        self.assertEqual(fake.count(), 1 + 1 + 2)

    def test_reindex_if_empty_seeds_an_empty_index_and_skips_a_filled_one(self):
        self.asset_record(self.vizag, "A1")
        self.db.flush()
        fake = FakeSearchClient()
        self.assertEqual(reindex(self.db, fake, only_if_empty=True)["asset"]["indexed"], 1)
        calls = len(fake.bulk_calls)
        self.assertIsNone(reindex(self.db, fake, only_if_empty=True))
        self.assertEqual(len(fake.bulk_calls), calls)


class VisibilityTests(SearchTestBase):
    def test_root_admin_searches_tickets_reports_and_assets_without_restriction(self):
        visibility = SearchService(self.db, self.admin).visibility()
        self.assertEqual(visibility, {
            "ticket": [],
            "report": [{"terms": {"status": sorted(ADMIN_REPORT_STATUSES)}}],
            "asset": [],
        })

    def test_report_statuses_match_the_admin_report_list(self):
        self.assertEqual(sorted(ADMIN_REPORT_STATUSES), sorted(InspectionService._WORKBENCH_STATUSES))

    def test_restricted_user_only_sees_granted_sites(self):
        role = self.role_with("SUPERVISOR", "ASSETS_LIST_VIEW", "INSPECTIONS_ADMIN_REPORTS_LIST_VIEW",
                              "REPORTS_VIEW")
        user = self.user_record("scoped", role, data_scope_mode="SELECTED")
        self.add(UserAccessScope, user_id=user.id, client_id=self.acme.id, site_id=None)
        visibility = SearchService(self.db, user).visibility()
        self.assertEqual(set(visibility), {"report", "asset"})  # no ticket permission
        site_scope = {"terms": {"site_id": [str(self.vizag.id)]}}
        self.assertEqual(visibility["asset"], [site_scope])
        self.assertEqual(visibility["report"], [site_scope, {"terms": {"status": sorted(ADMIN_REPORT_STATUSES)}}])

    def test_admin_report_list_needs_a_review_permission_too(self):
        role = self.role_with("VIEWER", "INSPECTIONS_ADMIN_REPORTS_LIST_VIEW")
        user = self.user_record("viewer", role)
        self.assertNotIn("report", SearchService(self.db, user).visibility())

    def test_customer_sees_only_approved_reports_that_were_shared(self):
        role = self.role_with("CUSTOMER", "INSPECTIONS_CUSTOMER_REPORTS_VIEW")
        customer = self.user_record("cust", role, data_scope_mode="SELECTED")
        self.add(UserAccessScope, user_id=customer.id, client_id=self.zen.id, site_id=self.pune.id)
        self.assertEqual(SearchService(self.db, customer).visibility(), {"report": [
            {"terms": {"site_id": [str(self.pune.id)]}},
            {"term": {"status": "APPROVED"}},
            {"terms": {"client_id": [str(self.zen.id)]}},
            {"terms": {"ticket_status": sorted(REPORT_SHARED_STATUSES)}},
        ]})

    def test_customer_without_granted_customer_sees_no_reports(self):
        role = self.role_with("CUSTOMER", "INSPECTIONS_CUSTOMER_REPORTS_VIEW")
        customer = self.user_record("cust", role, data_scope_mode="SELECTED")
        self.assertEqual(SearchService(self.db, customer).visibility(), {})

    def test_ticket_rules_follow_ticket_list_branches(self):
        engineer_role = self.role_with("SITE_ENGINEER", "MY_TICKETS_VIEW")
        engineer = self.user_record("eng", engineer_role, data_scope_mode="SELECTED")
        self.assertEqual(SearchService(self.db, engineer).visibility(),
                         {"ticket": [{"term": {"assigned_engineer_id": str(engineer.id)}}]})

        customer_role = self.role_with("CUSTOMER", "TICKETS_VIEW_ALL")
        customer = self.user_record("cust", customer_role, data_scope_mode="SELECTED")
        self.add(UserAccessScope, user_id=customer.id, client_id=self.zen.id, site_id=self.pune.id)
        self.assertEqual(SearchService(self.db, customer).visibility()["ticket"],
                         [{"terms": {"site_id": [str(self.pune.id)]}},
                          {"term": {"customer_user_id": str(customer.id)}}])

    def test_user_without_access_gets_empty_result_without_calling_opensearch(self):
        role = self.role_with("NOBODY")
        user = self.user_record("none", role)
        fake = FakeSearchClient()
        with patch.object(settings, "SEARCH_ENABLED", True):
            result = SearchService(self.db, user, fake).search("transformer")
        self.assertEqual((result.total, result.searchable_types, fake.bodies), (0, [], []))


class SearchApiTests(SearchTestBase):
    def setUp(self):
        super().setUp()
        self.http = TestClient(app)
        self.fake = FakeSearchClient()
        overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.user = self.admin
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(overrides)))
        patcher = patch("app.modules.search.router.get_search_client", lambda: self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        enabled = patch.object(settings, "SEARCH_ENABLED", True)
        enabled.start()
        self.addCleanup(enabled.stop)

    def test_results_and_facets_are_returned(self):
        ticket = self.ticket_record(self.vizag, "Transformer hot spot")
        self.fake.search_result = {
            "hits": {"total": {"value": 1}, "hits": [{"_source": build_documents(
                self.db, "ticket", [ticket.id])[ticket.id]}]},
            "aggregations": {
                "types": {"values": {"buckets": [{"key": "ticket", "doc_count": 1},
                                                 {"key": "asset", "doc_count": 4}]}},
                "statuses": {"values": {"buckets": [{"key": "OPEN", "doc_count": 1}]}},
                "customers": {"values": {"buckets": [{"key": f"{self.acme.id}|Acme Industries", "doc_count": 5}]}},
                "sites": {"values": {"buckets": []}},
            },
        }
        response = self.http.get("/api/search", params={"q": "  transformer   hot ", "type": "ticket"})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["query"], "transformer hot")
        self.assertEqual(data["items"][0]["id"], str(ticket.id))
        self.assertEqual(data["items"][0]["site_name"], "Vizag Plant")
        self.assertEqual(data["facets"]["types"][1], {"value": "asset", "label": "Assets", "count": 4})
        self.assertEqual(data["facets"]["customers"][0]["label"], "Acme Industries")
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        body = self.fake.bodies[0]
        self.assertEqual(body["post_filter"], {"bool": {"filter": [{"terms": {"type": ["ticket"]}}]}})
        # The type facet ignores its own selection so other counts stay visible.
        self.assertEqual(body["aggs"]["types"]["filter"], {"match_all": {}})

    def test_restricted_user_query_always_carries_tenant_filter(self):
        role = self.role_with("SUPERVISOR", "ASSETS_LIST_VIEW")
        self.user = self.user_record("scoped", role, data_scope_mode="SELECTED")
        self.add(UserAccessScope, user_id=self.user.id, client_id=self.zen.id, site_id=self.pune.id)
        response = self.http.get("/api/search", params={"q": "pump", "client_id": str(self.acme.id)})
        self.assertEqual(response.status_code, 200, response.text)
        allowed = self.fake.bodies[0]["query"]["bool"]["filter"][0]
        self.assertEqual(allowed, {"bool": {"should": [{"bool": {"filter": [
            {"term": {"type": "asset"}}, {"terms": {"site_id": [str(self.pune.id)]}}]}}],
            "minimum_should_match": 1}})

    def test_validation_and_unavailable_errors(self):
        self.assertEqual(self.http.get("/api/search", params={"q": "a"}).status_code, 422)
        self.assertEqual(self.http.get("/api/search", params={"q": "ab", "type": "user"}).status_code, 422)
        self.assertEqual(self.http.get("/api/search", params={"q": "ab", "type": "customer"}).status_code, 422)
        with patch.object(settings, "SEARCH_ENABLED", False):
            self.assertEqual(self.http.get("/api/search", params={"q": "pump"}).status_code, 503)

        def unreachable(_request):
            raise httpx.ConnectError("refused")

        self.fake = SearchClient(http=httpx.Client(transport=httpx.MockTransport(unreachable),
                                                   base_url="http://search"), index="x")
        response = self.http.get("/api/search", params={"q": "pump"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("temporarily unavailable", response.text)


class ClientTests(unittest.TestCase):
    def test_bulk_ndjson_and_error_parsing(self):
        seen = {}

        def handler(request):
            seen["body"] = request.content.decode()
            return httpx.Response(200, json={"errors": True, "items": [
                {"index": {"_id": "ticket:1", "status": 201}},
                {"delete": {"_id": "ticket:2", "status": 404}},
                {"index": {"_id": "ticket:3", "status": 400, "error": {"type": "mapper_parsing_exception"}}},
            ]})

        client = SearchClient(http=httpx.Client(transport=httpx.MockTransport(handler),
                                                base_url="http://search"), index="idx")
        failures = client.bulk([("ticket:1", "index", {"title": "a"}), ("ticket:2", "delete", None),
                                ("ticket:3", "index", {"title": "c"})])
        lines = [json.loads(line) for line in seen["body"].strip().split("\n")]
        self.assertEqual(lines[0], {"index": {"_index": "idx", "_id": "ticket:1"}})
        self.assertEqual(lines[2], {"delete": {"_index": "idx", "_id": "ticket:2"}})
        self.assertEqual(list(failures), ["ticket:3"])

    def test_shared_client_is_reused(self):
        client_module.get_search_client.cache_clear()
        self.addCleanup(client_module.get_search_client.cache_clear)
        self.assertIs(client_module.get_search_client(), client_module.get_search_client())


if __name__ == "__main__":
    unittest.main()
