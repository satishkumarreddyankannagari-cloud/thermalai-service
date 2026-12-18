from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.modules.inspections.service import InspectionService

APPROVED = "Keep under routine monitoring."


def test_joint_pdf_includes_only_confirmed_joints():
    from datetime import datetime

    from app.modules.inspections.joint_report_pdf import build_joint_report_pdf

    finding = {
        "location": "Joint 1",
        "maximum_temperature_c": 40.0,
        "severity": "CRITICAL",
        "recommendation": {"title": "Replace", "text": APPROVED, "severity": "CRITICAL"},
        "visualization": {},
    }
    rejected = dict(finding, location="Joint 2")
    rd = {
        "analyzed_at": "t1",
        "joint_analysis": {"findings": [finding, rejected], "images": {}, "thermal_profile_celsius": []},
        "joint_review": {
            "analyzed_at": "t1",
            "findings": [
                {"location": "Joint 1", "decision": "confirmed"},
                {"location": "Joint 2", "decision": "rejected"},
            ],
        },
    }
    inspection = SimpleNamespace(
        application_type="Cable Joint / Termination",
        inspection_number="INS-1",
        status="DRAFT",
    )

    template = SimpleNamespace(
        header_text="Acme Header",
        footer_text="Acme Footer",
        standard_clauses=["Limit A"],
        disclaimer="Disc text",
        logo_url="",
    )
    pdf = build_joint_report_pdf(
        inspection=inspection, rd=rd, generated_at=datetime(2026, 1, 1), template=template
    )

    from io import BytesIO

    pypdf = pytest.importorskip("pypdf")

    text = "".join(page.extract_text() for page in pypdf.PdfReader(BytesIO(pdf)).pages)
    assert pdf.startswith(b"%PDF")
    assert "Joint 1" in text
    assert "Joint 2" not in text
    assert "Acme Header" in text
    assert "Acme Footer" in text
    assert "Limit A" in text


def _service(details):
    service = InspectionService(MagicMock())
    inspection = SimpleNamespace(id=uuid4(), status="DRAFT", report_details=details, updated_at=None)
    service.repository = MagicMock()
    service.repository.get_by_id.return_value = inspection
    service._assert_analysis_writable = MagicMock()
    service._create_report_version = MagicMock()
    return service, inspection


def _details(decision="confirmed"):
    return {
        "analyzed_at": "t1",
        "joint_analysis": {
            "findings": [{"location": "J1", "recommendation": {"text": APPROVED}}],
        },
        "joint_review": {
            "analyzed_at": "t1",
            "findings": [{"location": "J1", "decision": decision}],
        },
    }


def _request(text, analyzed_at="t1", location="J1"):
    return SimpleNamespace(analyzed_at=analyzed_at, location=location, recommendation_text=text)


def test_edit_saves_override_for_confirmed_joint():
    service, inspection = _service(_details())
    user = SimpleNamespace(id=uuid4())

    service.submit_joint_recommendation_edit(inspection.id, _request("Check the joint next week."), user)

    item = inspection.report_details["joint_review"]["findings"][0]
    assert item["engineer_recommendation_text"] == "Check the joint next week."
    assert item["engineer_recommendation_edited_by"] == str(user.id)


def test_returning_to_approved_text_clears_override():
    details = _details()
    details["joint_review"]["findings"][0]["engineer_recommendation_text"] = "Custom text"
    service, inspection = _service(details)

    service.submit_joint_recommendation_edit(inspection.id, _request(APPROVED), SimpleNamespace(id=uuid4()))

    assert "engineer_recommendation_text" not in inspection.report_details["joint_review"]["findings"][0]


def test_rejected_joint_cannot_be_edited():
    service, inspection = _service(_details(decision="rejected"))

    with pytest.raises(HTTPException) as error:
        service.submit_joint_recommendation_edit(inspection.id, _request("Custom text"), SimpleNamespace(id=uuid4()))

    assert error.value.status_code == 422


def test_joint_submission_requires_completed_review():
    service, _ = _service({})
    inspection = SimpleNamespace(report_details={"analyzed_at": "t1", "joint_analysis": {"findings": []}})

    with pytest.raises(HTTPException) as error:
        service._assert_recommendations_ready_for_submission(inspection, {})
    assert error.value.status_code == 409

    inspection.report_details["joint_review"] = {"analyzed_at": "t1", "findings": []}
    service._assert_recommendations_ready_for_submission(inspection, {})


def test_joint_submission_skips_solar_recommendation_gate():
    service, _ = _service({})
    inspection = SimpleNamespace(
        report_details={
            "analyzed_at": "t1",
            "joint_analysis": {"findings": []},
            "joint_review": {"analyzed_at": "t1", "findings": []},
        }
    )

    service._assert_recommendations_ready_for_submission(
        inspection, {"recommendation_library_enforced": True}
    )


def test_stale_analysis_is_rejected():
    service, inspection = _service(_details())

    with pytest.raises(HTTPException) as error:
        service.submit_joint_recommendation_edit(
            inspection.id, _request("Custom text", analyzed_at="old"), SimpleNamespace(id=uuid4())
        )

    assert error.value.status_code == 409
