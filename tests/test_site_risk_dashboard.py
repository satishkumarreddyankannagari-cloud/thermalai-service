"""ST-130: Administrator dashboard site risk heatmap (open findings by site x severity)."""
import unittest
from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.main import app
from app.models.base import Base
from app.modules.assets.models import Asset
from app.modules.clients.models import Client
from app.modules.dashboard.critical_findings import critical_finding_records, reviewed_finding_records
from app.modules.dashboard.site_risk import canonical_severity, severity_columns
from app.modules.inspections.models import Inspection
from app.modules.roles.models import Role
from app.modules.severity_configuration.models import DefectClass
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket
from app.modules.users.models import User


def report(*findings):
    """findings: (defect_class, decision, override_severity or None) per panel."""
    return {
        "panels": [{"panel_index": index, "defect_class": defect}
                   for index, (defect, _decision, _severity) in enumerate(findings)],
        "findings_review": [
            {"panel_index": index, "review_decision": decision,
             **({"override_severity": severity} if severity else {})}
            for index, (_defect, decision, severity) in enumerate(findings)
        ],
    }


class SeverityHelperTests(unittest.TestCase):
    def test_aliases_map_to_configured_scale(self):
        self.assertEqual(canonical_severity("critical"), "Critical")
        self.assertEqual(canonical_severity("High"), "Major")
        self.assertEqual(canonical_severity("medium"), "Minor")
        self.assertEqual(canonical_severity("LOW"), "Advisory")
        self.assertEqual(canonical_severity(""), "Unclassified")
        self.assertEqual(canonical_severity("very_hot"), "Very Hot")

    def test_columns_keep_standard_order_then_extras_then_unclassified(self):
        self.assertEqual(severity_columns({"Unclassified", "Very Hot", "Minor"}),
                         ["Critical", "Major", "Minor", "Advisory", "Very Hot", "Unclassified"])

    def test_critical_records_unchanged_by_generalisation(self):
        data = report(("hot_spot", "confirmed", "Critical"), ("hot_spot", "confirmed", "Minor"))
        defaults = {"hot_spot": ("Hot spot", "Major")}
        critical = list(critical_finding_records(data["panels"], None, data["findings_review"],
                                                 "ELECTRICAL", defaults, {}))
        everything = list(reviewed_finding_records(data["panels"], None, data["findings_review"],
                                                   "ELECTRICAL", defaults, {}))
        self.assertEqual([r["panel_index"] for r in critical], [0])
        self.assertEqual(critical[0]["severity"], "Critical")
        self.assertEqual([r["severity"] for r in everything], ["Critical", "Minor"])


class SiteRiskDashboardTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine, expire_on_commit=False)
        self.http = TestClient(app)
        self.now = datetime.now(timezone.utc).replace(tzinfo=None)
        role = self.add(Role, id=uuid4(), name="ADMIN", parent_id=None, created_at=self.now,
                        updated_at=self.now, is_deleted=False)
        self.user = self.add(
            User, first_name="Root", last_name="Admin", email="admin@example.test", password_hash="unused",
            country_code="+91", phone="100", country="IN", city="Test", role_id=role.id,
            created_at=self.now, is_active=True, is_deleted=False,
        )
        self.add(DefectClass, ai_key="hot_spot", display_label="Hot spot", default_severity="Major",
                 created_at=self.now, updated_at=self.now)
        self.acme = self.client_record("Acme")
        self.zen = self.client_record("Zen")
        self.acme_north = self.site_record(self.acme, "North")
        self.acme_south = self.site_record(self.acme, "South")
        self.zen_plant = self.site_record(self.zen, "Plant")
        overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(overrides)))
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)

    # ── builders ──────────────────────────────────────────────────────────
    def add(self, model, **values):
        row = model(**values)
        self.db.add(row)
        self.db.flush()
        return row

    def client_record(self, name):
        return self.add(Client, name=name, client_code=name[:3].upper(), industry="Electrical",
                        service_model="TEST", created_at=self.now, updated_at=self.now)

    def site_record(self, client, name):
        return self.add(Site, client_id=client.id, name=name, code=name[:3].upper(),
                        created_at=self.now, updated_at=self.now)

    def inspect(self, site, data, status="IN_PROGRESS"):
        number = uuid4().hex[:8]
        asset = self.add(Asset, name=f"Panel {number}", code=number, asset_type="Electrical",
                         site_id=site.id, created_at=self.now, updated_at=self.now)
        ticket = self.add(Ticket, ticket_number=f"TKT-{number}", customer_user_id=self.user.id,
                          client_id=site.client_id, site_id=site.id, title="Inspection",
                          priority="NORMAL", status=status, created_at=self.now)
        return self.add(Inspection, inspection_number=f"INS-{number}", ticket_id=ticket.id,
                        asset_id=asset.id, application_type="ELECTRICAL", status="DRAFT",
                        report_details=data, created_at=self.now)

    def seed(self):
        # Acme North: 2 Critical + 1 Major (default severity).
        self.north = self.inspect(self.acme_north, report(
            ("hot_spot", "confirmed", "Critical"), ("hot_spot", "edited", "critical"),
            ("hot_spot", "confirmed", None)))
        # Acme South: 1 Critical; dismissed and Normal panels are not open findings.
        self.inspect(self.acme_south, report(
            ("hot_spot", "confirmed", "Critical"), ("hot_spot", "rejected", "Critical"),
            ("normal", "confirmed", None)))
        # Zen Plant: 1 Minor ("medium" alias), 1 Advisory ("low" alias).
        self.inspect(self.zen_plant, report(
            ("hot_spot", "confirmed", "medium"), ("hot_spot", "confirmed", "low")))
        # Closed ticket: excluded even though Critical.
        self.inspect(self.zen_plant, report(("hot_spot", "confirmed", "Critical")), status="CLOSED")

    # ── tests ─────────────────────────────────────────────────────────────
    def test_heatmap_counts_open_findings_by_site_and_severity_riskiest_first(self):
        self.seed()
        response = self.http.get("/api/dashboard/site-risk")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["severities"], ["Critical", "Major", "Minor", "Advisory"])
        self.assertEqual(data["total_findings"], 6)
        self.assertEqual(data["total_sites"], 3)
        self.assertEqual({t["label"]: t["count"] for t in data["totals"]},
                         {"Critical": 3, "Major": 1, "Minor": 1, "Advisory": 1})
        rows = [(r["client_name"], r["site_name"], r["total"],
                 {c["label"]: c["count"] for c in r["cells"]}) for r in data["rows"]]
        self.assertEqual(rows, [
            ("Acme", "North", 3, {"Critical": 2, "Major": 1}),
            ("Acme", "South", 1, {"Critical": 1}),
            ("Zen", "Plant", 2, {"Minor": 1, "Advisory": 1}),
        ])
        self.assertEqual([c["client_name"] for c in data["customers"]], ["Acme", "Zen"])

    def test_heatmap_customer_filter_and_pagination(self):
        self.seed()
        data = self.http.get("/api/dashboard/site-risk", params={"client_id": str(self.zen.id)}).json()
        self.assertEqual([r["site_name"] for r in data["rows"]], ["Plant"])
        self.assertEqual(len(data["customers"]), 2)  # filter list still offers every customer
        page2 = self.http.get("/api/dashboard/site-risk", params={"page": 2, "page_size": 2}).json()
        self.assertEqual([r["site_name"] for r in page2["rows"]], ["Plant"])
        self.assertEqual(page2["total_sites"], 3)

    def test_drill_down_lists_site_findings_for_one_severity(self):
        self.seed()
        response = self.http.get("/api/dashboard/details", params={
            "section": "site_findings", "site_id": str(self.acme_north.id), "severity": "Critical"})
        self.assertEqual(response.status_code, 200, response.text)
        page = response.json()
        self.assertEqual(page["total"], 2)
        self.assertEqual({item["severity"] for item in page["items"]}, {"Critical"})
        self.assertEqual({item["panel_index"] for item in page["items"]}, {0, 1})
        everything = self.http.get("/api/dashboard/details", params={
            "section": "site_findings", "site_id": str(self.acme_north.id)}).json()
        self.assertEqual(everything["total"], 3)

    def test_drill_down_requires_site_and_rejects_misplaced_filters(self):
        self.assertEqual(self.http.get("/api/dashboard/details", params={"section": "site_findings"}).status_code, 422)
        self.assertEqual(self.http.get("/api/dashboard/details", params={
            "section": "findings", "site_id": str(self.acme_north.id)}).status_code, 422)

    def test_open_scope_finding_detail_returns_non_critical_finding(self):
        self.seed()
        url = f"/api/dashboard/findings/{self.north.id}/2"
        self.assertEqual(self.http.get(url, params={"include_previews": False}).status_code, 404)
        response = self.http.get(url, params={"include_previews": False, "scope": "open"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["severity"], "Major")

    def test_critical_kpi_is_unchanged(self):
        self.seed()
        data = self.http.get("/api/dashboard").json()
        self.assertEqual(data["critical_findings"], 3)

    def test_empty_heatmap(self):
        data = self.http.get("/api/dashboard/site-risk").json()
        self.assertEqual(data["rows"], [])
        self.assertEqual(data["total_findings"], 0)
        self.assertEqual(data["severities"], ["Critical", "Major", "Minor", "Advisory"])


if __name__ == "__main__":
    unittest.main()
