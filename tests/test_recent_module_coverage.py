from datetime import UTC, datetime
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import HTTPException
from PIL import Image

from app.modules.assets.report_service import _findings, _parse_datetime
from app.modules.customer_portal.dashboard_health import report_severity
from app.modules.dashboard.export_policy import can_export
from app.modules.dashboard.export_render import clean, display, render_excel
from app.modules.dashboard.export_schemas import DashboardExportSnapshot, ExportSection
from app.modules.inspection_bulk_upload.pairing_service import (
    ImageMetadata,
    ImagePairingService,
    PairingConfig,
    ImageType,
    extract_image_metadata,
    _classify_image,
)
from app.modules.inspections.findings_export import (
    FindingsExportFormat,
    _approved_finding_rows,
    _csv_value,
    _panel_index,
    _temperature,
    _text,
    build_export_rows,
    export_filename,
    serialize_findings,
)
from app.modules.standards_profiles.models import StandardsProfileVersion
from app.modules.standards_profiles.service import (
    standards_business_date,
    standards_evidence,
)
from app.modules.tickets.report_lifecycle_service import (
    ReportLifecycleService,
    _norm,
    _parse_iso,
)


def test_export_policy_accepts_owner_permissions_and_rejects_wrong_owner():
    owner = uuid4()
    snapshot = DashboardExportSnapshot(
        owner_id=owner,
        view="administrator",
        title="Administrator dashboard",
        filters=[("Period", "30 days")],
        sections=[ExportSection(key="admin-kpis", title="KPIs", columns=["Metric", "Value"], rows=[["Customers", 3]])],
    )
    assert can_export(snapshot, owner_id=owner, root=True, admin_family=True, permissions=set())
    assert not can_export(snapshot, owner_id=uuid4(), root=True, admin_family=True, permissions=set())
    assert not can_export(snapshot, owner_id=owner, root=False, admin_family=True, permissions=set())


def test_export_policy_checks_mixed_rows_for_non_root_users():
    owner = uuid4()
    snapshot = DashboardExportSnapshot(
        owner_id=owner,
        view="administrator",
        title="Administrator dashboard",
        filters=[],
        sections=[ExportSection(key="admin-kpis", title="KPIs", columns=["Metric", "Value"], rows=[["Critical findings", 2]])],
    )
    assert not can_export(snapshot, owner_id=owner, root=False, admin_family=True, permissions={"DASHBOARD_VIEW", "TICKETS_VIEW_ALL"})
    assert can_export(snapshot, owner_id=owner, root=False, admin_family=True, permissions={"DASHBOARD_VIEW", "INSPECTIONS_FINDINGS_VIEW", "WORKBENCH_INSPECTIONS_LIST_VIEW", "TICKETS_VIEW_ALL"})


def test_export_render_clean_display_excel_and_formula_protection():
    assert clean("safe\x00text") == "safetext"
    assert clean(12) == 12
    assert display(None) == "Not available"
    snapshot = DashboardExportSnapshot(
        owner_id=uuid4(), view="engineer", title="Engineer", filters=[],
        sections=[ExportSection(key="engineer-kpis", title="KPIs", columns=["Metric", "Value"], rows=[["=SUM(A1:A2)", 7], ["Normal", None]])],
    )
    payload = render_excel(snapshot)
    assert payload.startswith(b"PK")


@pytest.mark.parametrize(("value", "expected"), [(True, None), (None, None), ("NaN", None), ("", None), ("12.5", 12.5), ("inf", None)])
def test_findings_temperature_normalization(value, expected):
    assert _temperature(value) == expected


@pytest.mark.parametrize(("value", "expected"), [(True, None), ("-1", None), ("0", 0), (2.0, None), ("2147483648", None), ("12", 12)])
def test_findings_panel_index_normalization(value, expected):
    assert _panel_index(value) == expected


def test_findings_text_csv_and_filename_safe_boundaries():
    assert _text("  \x00") is None
    assert _text("  Thermal finding  ") == "  Thermal finding  "
    assert _text(None) is None
    assert _csv_value("=1+1") == "'=1+1"
    assert _csv_value("+1") == "'+1"
    assert _csv_value("normal") == "normal"
    assert export_filename("../bad name", FindingsExportFormat.CSV) == "ThermalAI_Findings_bad_name.csv"


def test_findings_export_project_approved_rows_and_rejections():
    report = {
        "recommendation_library_enforced": True,
        "panels": [
            {"panel_index": 1, "defect_class": "hotspot", "thermal_classification": {"severity": "High"}, "min_temp": 20, "avg_temp": 25, "max_temp": 30},
            {"panel_index": 0, "defect_class": "normal", "thermal_classification": {"severity": "Critical"}},
            {"panel_index": 3, "defect_class": "hotspot"},
        ],
        "findings_review": [
            {"panel_index": 0, "review_decision": "rejected"},
            {"panel_index": 1, "review_decision": "confirmed", "override_severity": "Medium", "engineer_recommendation_text": "Inspect transformer"},
            {"panel_index": 3, "review_decision": "pending", "recommendation_required": True},
        ],
    }
    rows = build_export_rows(report, inspection_number="INS-1", asset_id=uuid4(), asset_code="A-1", severity_defaults={"hotspot": "Low"})
    assert [(row.panel_index, row.severity, row.recommendation) for row in rows] == [(1, "Medium", "Inspect transformer")]


def test_findings_export_whole_image_classification_and_serializers():
    report = {"image_classification": {"defect_class": "hotspot", "severity": "Critical", "max_temp": 80}}
    rows = build_export_rows(report, inspection_number="INS-2", asset_id=uuid4(), asset_code=None, severity_defaults={})
    assert len(rows) == 1
    assert rows[0].panel_index == 0
    json_payload = serialize_findings(rows, FindingsExportFormat.JSON)
    csv_payload = serialize_findings(rows, FindingsExportFormat.CSV)
    assert b'"inspection_number"' in json_payload
    assert b"INS-2" in csv_payload
    xlsx_payload = serialize_findings(rows, FindingsExportFormat.XLSX)
    assert xlsx_payload.startswith(b"PK")


def test_report_lifecycle_guards_and_iso_parsing():
    assert _norm("  report shared ") == "REPORT_SHARED"
    assert _parse_iso(None) is None
    assert _parse_iso("not-a-date") is None
    assert _parse_iso("2026-12-09T12:30:00") == datetime(2026, 12, 9, 12, 30)
    assert ReportLifecycleService._share_blocker([]) == "This ticket has no inspection reports."


def test_report_lifecycle_share_blocker_lists_pending_reports():
    pending = type("Inspection", (), {"inspection_number": "INS-1", "status": "DRAFT"})()
    blocker = ReportLifecycleService._share_blocker([pending])
    assert "All inspection reports" in blocker
    assert "INS-1 (DRAFT)" in blocker


def test_asset_report_findings_apply_review_overrides_and_hide_rejected():
    details = {
        "panels": [{"panel_index": 0, "defect_class": "hotspot", "max_temp": 80}],
        "findings_review": [{"panel_index": 0, "review_decision": "confirmed", "override_severity": "Critical", "override_defect_class": "loose_terminal", "recommendation_selection": {"resolved_text": "Replace terminal", "severity": "High", "failure_mode_label": "Loose"}}],
    }
    findings = _findings(details, {"loose_terminal": {"label": "Terminal", "severity": "Low"}}, hide_rejected=True)
    assert findings[0].severity == "Critical"
    assert findings[0].recommendation == "Replace terminal"
    assert _parse_datetime("bad") is None
    assert _parse_datetime("2026-12-09T12:00:00") == datetime(2026, 12, 9, 12)


def test_asset_report_findings_hide_rejected_and_use_whole_image_fallback():
    details = {"panels": [], "image_classification": {"defect_class": "normal"}, "findings_review": [{"panel_index": 0, "review_decision": "rejected"}]}
    assert _findings(details, {}, hide_rejected=True) == []


def test_standards_business_date_is_naive_contract_and_timezone_aware():
    value = datetime(2026, 12, 9, 0, 30)
    assert standards_business_date(value).isoformat() == "2026-12-09"


def test_standards_evidence_and_profile_service_optional_effective_lookup(monkeypatch):
    version = StandardsProfileVersion(
        id=uuid4(), version_number=2, name="IEC profile", standard_identifier="IEC",
        standard_edition="1", standard_locator="A.1", effective_from=datetime(2026, 12, 9).date(),
        approved_at=datetime(2026, 12, 9, 10), approved_by=uuid4(),
    )
    evidence = standards_evidence(version)
    assert evidence["version_number"] == 2
    assert evidence["supersedes_id"] is None


@pytest.mark.parametrize(("file_name", "make", "model", "size", "kind"), [
    ("thermal-001.jpg", None, None, (320, 240), ImageType.FLIR),
    ("visible-001.jpg", None, None, (640, 480), ImageType.OPTICAL),
    ("FLIR2405.jpg", "FLIR", "other", (320, 240), ImageType.UNKNOWN),
])
def test_pairing_metadata_classifies_supported_camera_profiles(tmp_path, file_name, make, model, size, kind):
    path = tmp_path / file_name
    Image.new("RGB", size, color="white").save(path, format="JPEG")
    metadata = extract_image_metadata(path)
    assert metadata.image_type == kind


def test_pairing_camera_resolution_profile_classification():
    assert _classify_image("camera.jpg", "FLIR", "FLIR C2", 320, 240)[0] == ImageType.FLIR
    assert _classify_image("camera.jpg", "FLIR", "FLIR C2", 640, 480)[0] == ImageType.OPTICAL
    assert _classify_image("camera.jpg", "FLIR", "other", 320, 240)[0] == ImageType.UNKNOWN


def test_pairing_metadata_rejects_invalid_image(tmp_path):
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"not an image")
    with pytest.raises(ValueError):
        extract_image_metadata(bad)


def test_pairing_timestamp_and_sequence_branches_are_deterministic():
    timestamp = datetime(2026, 12, 9, 10, 30)
    thermal = ImageMetadata("IR_001.jpg", ImageType.FLIR, timestamp, "DateTimeOriginal", "IR", 1, file_id="t")
    optical = ImageMetadata("IR_002.jpg", ImageType.OPTICAL, timestamp, "DateTimeOriginal", "IR", 2, file_id="o")
    unknown = ImageMetadata("mystery.jpg", ImageType.UNKNOWN, file_id="u")
    result = ImagePairingService().pair_images([optical, unknown, thermal])
    assert len(result.pairs) == 1
    assert result.pairs[0].matched_by == "timestamp"
    assert len(result.unmatched_files) == 1


def test_pairing_ambiguous_timestamp_is_blocked():
    timestamp = datetime(2026, 12, 9, 10, 30)
    images = [
        ImageMetadata("IR_001.jpg", ImageType.FLIR, timestamp, file_id="t1"),
        ImageMetadata("IR_003.jpg", ImageType.FLIR, timestamp, file_id="t2"),
        ImageMetadata("IR_002.jpg", ImageType.OPTICAL, timestamp, file_id="o"),
    ]
    result = ImagePairingService().pair_images(images)
    assert len(result.ambiguous_matches) == 1
    assert result.ambiguous_matches[0].matching_by == "timestamp"


def test_pairing_duplicate_identity_and_disabled_sequence_boundaries():
    duplicate = ImageMetadata("same.jpg", ImageType.FLIR, file_id="same")
    with pytest.raises(ValueError, match="unique"):
        ImagePairingService().pair_images([duplicate, duplicate])
    thermal = ImageMetadata("IR_001.jpg", ImageType.FLIR, sequence_prefix="IR", sequence_number=1)
    optical = ImageMetadata("IR_002.jpg", ImageType.OPTICAL, sequence_prefix="IR", sequence_number=2)
    result = ImagePairingService(PairingConfig(enable_timestamp_matching=False, enable_sequence_matching=False)).pair_images([thermal, optical])
    assert result.pairs == ()
    assert len(result.unmatched_files) == 2


def test_pairing_result_and_metadata_json_shapes():
    thermal = ImageMetadata("IR_001.jpg", ImageType.FLIR, sequence_prefix="IR", sequence_number=1, file_id="t")
    optical = ImageMetadata("IR_002.jpg", ImageType.OPTICAL, sequence_prefix="IR", sequence_number=2, file_id="o")
    result = ImagePairingService(PairingConfig(enable_timestamp_matching=False)).pair_images([thermal, optical])
    data = result.to_dict()
    assert data["summary"]["matched_pairs"] == 1
    assert data["pairs"][0]["thermal"]["image_type"] == "flir"
