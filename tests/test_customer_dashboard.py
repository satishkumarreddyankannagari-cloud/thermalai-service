import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.main import app
from app.models.base import Base
from app.modules.assets.models import Asset
from app.modules.clients.models import Client
from app.modules.customer_portal.dashboard_health import report_severity
from app.modules.inspections.findings_export import build_export_rows
from app.modules.inspections.models import Inspection, InspectionReportVersion
from app.modules.permissions.models import Permission
from app.modules.role_permissions.models import RolePermission
from app.modules.roles.models import Role
from app.modules.sites.coordinates import ensure_site_coordinates
from app.modules.sites.models import Site
from app.modules.sites.schemas import SiteUpdate
from app.modules.tickets.models import Ticket, TicketSchedule
from app.modules.tickets.report_lifecycle_service import REPORT_SHARED_STATUSES
from app.modules.users.models import User


def details(*severities):
    return {"panels": [
        {"panel_index": index, "defect_class": "normal" if value == "Normal" else "test_defect",
         "severity": value}
        for index, value in enumerate(severities)
    ]}


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine, expire_on_commit=False)
        self.http = TestClient(app)
        self.now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.role = self.add(Role, name="CUSTOMER", created_at=self.now, updated_at=self.now, is_deleted=False)
        self.customer = self.add(Client, name="Client", client_code="C", industry="Electrical",
                                 service_model="TEST", created_at=self.now, updated_at=self.now)
        self.site = self.site_record("Visible", "V")
        self.hidden_site = self.site_record("Hidden", "H")
        self.user = self.add(
            User, first_name="Test", last_name="Customer", email="customer@example.test",
            password_hash="unused", country_code="+91", phone="100", country="IN", city="Test",
            role_id=self.role.id, site_id=self.site.id, client_id=self.customer.id,
            created_at=self.now, is_active=True, is_deleted=False,
        )
        self.permissions = {}
        for code in ("DASHBOARD_VIEW", "CUSTOMER_DASHBOARD_VIEW", "CUSTOMER_HISTORY_VIEW", "CUSTOMER_SCHEDULE_VIEW",
                     "INSPECTIONS_CUSTOMER_DOWNLOAD_VIEW"):
            permission = self.add(Permission, name=code, created_at=self.now)
            self.permissions[code] = self.add(RolePermission, role_id=self.role.id, permission_id=permission.id)
        overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(overrides)))
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)

    def add(self, model, **values):
        if model is Role:
            values.setdefault("id", uuid4())
        row = model(**values)
        self.db.add(row)
        self.db.flush()
        return row

    def site_record(self, name, code):
        return self.add(Site, client_id=self.customer.id, name=name, code=code, latitude=17.4,
                        longitude=78.4, created_at=self.now, updated_at=self.now)

    def asset(self, code, site=None, **fields):
        return self.add(Asset, name=code, code=code, asset_type="Electrical",
                        site_id=(site or self.site).id, created_at=self.now, updated_at=self.now, **fields)

    def ticket(self, number, status, site=None):
        return self.add(Ticket, ticket_number=f"TKT-{number}", customer_user_id=self.user.id,
                        client_id=self.customer.id, site_id=(site or self.site).id, title="Inspection",
                        priority="NORMAL", status=status, created_at=self.now)

    def inspection(self, ticket, asset, number, report, offset=0, application="ELECTRICAL", status="APPROVED"):
        return self.add(Inspection, inspection_number=f"INS-{number}", ticket_id=ticket.id,
                        asset_id=asset.id, application_type=application, status=status, report_details=report,
                        created_at=self.now + timedelta(days=offset))

    def visit(self, ticket, number, offset):
        self.add(TicketSchedule, ticket_id=ticket.id, schedule_number=f"SCH-{number}",
                 scheduled_at=self.now + timedelta(days=offset), created_by=self.user.id, created_at=self.now)

    def summary(self):
        return self.http.get("/api/customer/dashboard/site-health")

    def test_existing_dashboard_preserves_response_and_site_scope(self):
        visible = self.asset("VISIBLE")
        self.asset("HIDDEN", self.hidden_site)

        response = self.http.get("/api/customer/dashboard")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["summary"]["total_assets"], 1)
        self.assertEqual(len(data["sites"]), 1)
        self.assertEqual(data["sites"][0]["site_id"], str(self.site.id))
        self.assertEqual(data["sites"][0]["assets"][0]["asset_id"], str(visible.id))
        self.assertEqual(data["sites"][0]["assets"][0]["severity"], "No data")

    def test_dashboard_endpoints_enforce_their_own_permissions(self):
        self.db.delete(self.permissions["CUSTOMER_DASHBOARD_VIEW"])
        self.db.flush()
        self.assertEqual(self.http.get("/api/customer/dashboard").status_code, 403)
        self.assertEqual(self.summary().status_code, 200)

    def test_dashboard_counts_latest_approved_snapshots_and_limits_site_access(self):
        active = self.asset("A")
        normal = self.asset("B")
        unassessed = self.asset("C")
        self.asset("D", is_active=False)
        self.asset("E", is_deleted=True)
        hidden = self.asset("F", self.hidden_site)
        shared = self.ticket(1, REPORT_SHARED_STATUSES[0])
        self.inspection(shared, active, 1, details("Critical"), offset=-4)
        latest = self.inspection(shared, active, 2, details("Critical"), offset=-3)
        self.add(InspectionReportVersion, inspection_id=latest.id, version_number=1,
                 version_status="APPROVED", report_details=details("Major", "Minor"),
                 created_at=self.now, reviewed_at=self.now)
        self.inspection(shared, active, 3, details("Low"), offset=-2, application="SOLAR")
        self.inspection(shared, normal, 4, details("Normal"), offset=-1)
        self.inspection(shared, active, 5, details("Critical"), status="DRAFT")
        hidden_ticket = self.ticket(2, REPORT_SHARED_STATUSES[0], self.hidden_site)
        self.inspection(hidden_ticket, hidden, 6, details("Critical"))
        draft = self.ticket(3, "DRAFT")
        self.inspection(draft, active, 7, details("Critical"))
        self.visit(self.ticket(4, "SITE_VISIT_SCHEDULED"), 1, 2)
        self.visit(self.ticket(5, "SITE_VISIT_SCHEDULED", self.hidden_site), 2, 1)
        self.visit(self.ticket(6, "CANCELLED"), 3, 1)
        self.visit(self.ticket(7, "SITE_VISIT_SCHEDULED"), 4, -1)

        response = self.summary()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        data = response.json()
        self.assertEqual(len(data["sites"]), 1)
        site = data["sites"][0]
        self.assertEqual(site["site_name"], "Visible")
        self.assertCountEqual(
            [(row["asset_id"], row["name"], row["code"], row["severity"]) for row in site["assets"]],
            [(str(asset.id), asset.name, asset.code, severity)
             for asset, severity in [(active, "High"), (normal, "Normal"), (unassessed, None)]],
        )
        self.assertEqual(site["counts"], dict(Critical=0, High=1, Medium=0, Low=0, Normal=1))
        self.assertEqual((site["total_assets"], site["unassessed"], site["worst_open_severity"]), (3, 1, "High"))
        self.assertEqual([row["inspection_number"] for row in data["recent_inspections"]],
                         ["INS-4", "INS-3", "INS-2", "INS-1"])
        self.assertEqual(data["recent_inspections_total"], 4)
        self.assertEqual([row["ticket_number"] for row in data["upcoming_visits"]], ["TKT-4"])
        self.assertEqual(data["upcoming_visits_total"], 1)
        self.assertTrue(data["can_download_reports"])

    def test_upcoming_visit_count_includes_all_visible_visits_beyond_preview(self):
        for number in range(1, 8):
            self.visit(self.ticket(number, "SITE_VISIT_SCHEDULED"), number, number)
        self.visit(self.ticket(8, "SITE_VISIT_SCHEDULED", self.hidden_site), 8, 1)
        self.visit(self.ticket(9, "CANCELLED"), 9, 1)
        self.visit(self.ticket(10, "SITE_VISIT_SCHEDULED"), 10, -1)

        response = self.summary()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["upcoming_visits_total"], 7)
        self.assertEqual([row["ticket_number"] for row in data["upcoming_visits"]],
                         [f"TKT-{number}" for number in range(1, 6)])

    def test_dashboard_history_sorts_ids_and_loads_details_only_for_the_latest_five(self):
        from app.modules.customer_portal.service import CustomerPortalService

        asset = self.asset("A")
        ticket = self.ticket(1, REPORT_SHARED_STATUSES[0])
        for number in (3, 1, 7, 2, 6, 4, 5):
            self.inspection(ticket, asset, number, details("Normal"), offset=number)

        response = self.summary()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["recent_inspections_total"], 7)
        self.assertEqual(len(response.json()["recent_inspections"]), 5)

        queries = []

        def observe_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
            queries.append(statement.upper())

        event.listen(self.engine, "before_cursor_execute", observe_sql)
        try:
            history = CustomerPortalService(self.db).dashboard_history({self.site.id})
        finally:
            event.remove(self.engine, "before_cursor_execute", observe_sql)

        self.assertEqual([item.inspection_number for item in history],
                         ["INS-7", "INS-6", "INS-5", "INS-4", "INS-3"])
        self.assertEqual(len(queries), 2)
        self.assertIn("ORDER BY", queries[0])
        self.assertIn("LIMIT", queries[0])
        self.assertNotIn("REPORT_DETAILS", queries[0])
        self.assertIn("REPORT_DETAILS", queries[1])
        self.assertNotIn("ORDER BY", queries[1])

    def test_empty_data_and_section_permissions(self):
        self.db.delete(self.permissions["CUSTOMER_HISTORY_VIEW"])
        self.db.delete(self.permissions["CUSTOMER_SCHEDULE_VIEW"])
        self.db.flush()
        data = self.summary().json()
        self.assertEqual(data["sites"][0]["total_assets"], 0)
        self.assertIsNone(data["sites"][0]["worst_open_severity"])
        self.assertEqual(data["recent_inspections"], [])
        self.assertEqual(data["recent_inspections_total"], 0)
        self.assertEqual(data["upcoming_visits"], [])
        self.assertEqual(data["upcoming_visits_total"], 0)
        self.assertFalse(data["can_download_reports"])

    def test_unassigned_customer_has_empty_access(self):
        self.user.client_id = self.user.site_id = None
        self.user.data_scope_mode = "ALL"
        self.db.flush()
        self.assertEqual(self.summary().json()["sites"], [])

    def test_denies_missing_permission_and_non_customer(self):
        self.db.delete(self.permissions["DASHBOARD_VIEW"])
        self.db.flush()
        self.assertEqual(self.summary().status_code, 403)
        self.role.name = "ADMIN"
        self.db.flush()
        self.assertEqual(self.summary().status_code, 403)

    def test_openapi_exposes_typed_route(self):
        item = app.openapi()["paths"]["/api/customer/dashboard/site-health"]["get"]
        self.assertIn("CustomerDashboardResponse", str(item["responses"]["200"]))
        self.assertIn("403", item["responses"])
        legacy = app.openapi()["paths"]["/api/customer/dashboard"]["get"]
        self.assertIn("CustomerDashboardResponse", str(legacy["responses"]["200"]))
        self.assertNotEqual(item["responses"]["200"], legacy["responses"]["200"])


class HealthTests(unittest.TestCase):
    def test_customer_findings_preserve_zero_delta_t(self):
        from app.modules.customer_portal.service import CustomerPortalService

        inspection = Inspection(
            id=uuid4(), inspection_number="INS-ZERO",
            report_details={"panels": [{"panel_index": 0, "defect_class": "normal",
                                        "delta_t": 0, "thermal_classification": {"delta_t": 5}}]},
        )
        findings = CustomerPortalService(None)._findings(inspection)
        self.assertEqual(findings[0].delta_t, 0)

    def test_unified_severities_and_unassessed(self):
        for value, expected in ((" critical ", "Critical"), ("Major", "High"), ("High", "High"),
                                ("Minor", "Medium"), ("Medium", "Medium"), ("Advisory", "Low"),
                                ("Low", "Low"), ("Normal", "Normal"), ("Custom", None)):
            with self.subTest(value=value):
                self.assertEqual(report_severity([("fault", value)]), expected)
        self.assertEqual(report_severity([("normal", "Low")]), "Normal")
        self.assertIsNone(report_severity([]))

    def test_existing_export_projection_preserves_legacy_severity_and_order(self):
        report = details("Low", "Major")
        report["panels"].reverse()
        rows = build_export_rows(report, inspection_number="INS-1", asset_id=uuid4(),
                                 asset_code="A", severity_defaults={})
        self.assertEqual([(row.panel_index, row.severity) for row in rows], [(0, "Low"), (1, "Major")])

    def test_coordinates_upgrade_and_validation(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE sites (id INTEGER PRIMARY KEY)"))
            connection.execute(text("INSERT INTO sites (id) VALUES (1)"))
        ensure_site_coordinates(engine)
        ensure_site_coordinates(engine)
        self.assertEqual({column["name"] for column in inspect(engine).get_columns("sites")},
                         {"id", "latitude", "longitude"})
        with engine.connect() as connection:
            self.assertEqual(tuple(connection.execute(text("SELECT latitude, longitude FROM sites")).one()),
                             (None, None))
        self.assertEqual(SiteUpdate(latitude=0, longitude=0).latitude, 0)
        self.assertEqual(SiteUpdate(latitude=None, longitude=None).model_dump(exclude_unset=True),
                         {"latitude": None, "longitude": None})
        self.assertEqual(SiteUpdate(name="Rename").model_dump(exclude_unset=True), {"name": "Rename"})
        for fields in ({"latitude": 17}, {"latitude": None, "longitude": 0},
                       {"latitude": 100, "longitude": 0}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                SiteUpdate(**fields)
