import base64
import runpy
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.modules.inspections.thermal_inspection_analysis import (
    InvalidJointAnalysis,
    map_joint_analysis,
)
from app.modules.inspections.thermal_report_data import merge_report_patch


def sample_result():
    image = base64.b64encode(b"\xff\xd8\xfftest").decode("ascii")
    return {
        "workflow": "joint-detection",
        "results": [{
            "Location": "Joint 1",
            "Ref Temp": 20,
            "Max Temp": 32,
            "Delta T": 12,
            "Recommendation as per NETA": "Unvalidated recommendation",
        }],
        "thermal_profile_celsius": [20, 32],
        "images": {"det_image.jpg": image, "hotspot_thermal.jpg": image},
    }


@pytest.mark.parametrize(
    ("joints_url", "legacy_url", "expected"),
    [
        ("http://joints:8005", None, "http://joints:8005"),
        (None, "http://legacy:8005", "http://legacy:8005"),
        ("http://joints:8005", "http://legacy:8005", "http://joints:8005"),
        ("", "http://legacy:8005", ""),
        (None, None, ""),
    ],
)
def test_joints_service_url_configuration(monkeypatch, joints_url, legacy_url, expected):
    from app.modules.inspections import ai_service_config

    for name, value in (("JOINTS_AI_BASE_URL", joints_url), ("THERMAL_AI_BASE_URL", legacy_url)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    config = runpy.run_path(ai_service_config.__file__)
    assert config["SERVICE_URL_MAP"]["joints"] == expected


def test_joint_mapping_fails_closed_for_severity_and_prediction():
    result = map_joint_analysis(sample_result())
    finding = result["joint_analysis"]["findings"][0]
    assert finding["detection_type"] == "joint"
    assert finding["legacy_delta_c"] == 12
    assert finding["adjacent_phase_delta_c"] is None
    assert finding["severity"] is None
    assert finding["time_to_failure"]["status"] == "NOT_ESTIMABLE"
    assert finding["time_to_failure"]["range"] is None
    assert "Recommendation as per NETA" not in str(result)


@pytest.mark.parametrize("change", ["workflow", "temperature", "image"])
def test_joint_mapping_rejects_invalid_upstream_data(change):
    payload = sample_result()
    if change == "workflow":
        payload["workflow"] = "motor"
    elif change == "temperature":
        payload["results"][0]["Max Temp"] = float("nan")
    else:
        payload["images"]["det_image.jpg"] = "not-base64"
    with pytest.raises(InvalidJointAnalysis):
        map_joint_analysis(payload)


def test_client_cannot_replace_joint_analysis_in_report_patch():
    saved = {"joint_analysis": {"findings": [{"severity": None}]}}
    submitted = {"joint_analysis": {"findings": [{"severity": "normal"}]}, "notes": "OK"}
    merged = merge_report_patch(saved, submitted)
    assert merged["joint_analysis"] == saved["joint_analysis"]
    assert merged["notes"] == "OK"


def test_hotspot_can_have_no_reference_without_inventing_a_delta():
    payload = sample_result()
    payload["results"][0].update(
        {"Location": "Hotspot 1", "Ref Temp": None, "Delta T": None}
    )
    finding = map_joint_analysis(payload)["joint_analysis"]["findings"][0]
    assert finding["detection_type"] == "hotspot"
    assert finding["legacy_reference_temperature_c"] is None
    assert finding["legacy_delta_c"] is None


def test_joint_visualizations_are_associated_with_the_correct_measurement():
    payload = sample_result()
    payload["results"].append({"Location": "Hotspot 1", "Ref Temp": 20, "Max Temp": 45, "Delta T": 25})
    image = payload["images"]["det_image.jpg"]
    first = {"crop_image": image, "histogram": {"edges": [20, 30, 40], "counts": [2, 2]}, "surface": [[20, 21], [31, 32]]}
    second = {"crop_image": image, "histogram": {"edges": [40, 50], "counts": [4]}, "surface": [[40, 41], [44, 45]]}
    payload["visuals"] = {"Hotspot 1": second, "Joint 1": first}
    findings = map_joint_analysis(payload)["joint_analysis"]["findings"]
    assert findings[0]["visualization"] == first
    assert findings[1]["visualization"] == second


@pytest.mark.parametrize("change", ["location", "duplicate", "null", "crop", "edges", "counts", "surface", "nan"])
def test_joint_mapping_rejects_malformed_visualizations(change):
    payload = sample_result()
    visual = {"crop_image": payload["images"]["det_image.jpg"], "histogram": {"edges": [20, 30], "counts": [4]}, "surface": [[20, 21], [29, 30]]}
    payload["visuals"] = {"Joint 1": visual}
    if change == "location":
        payload["visuals"] = {"Joint 2": visual}
    elif change == "duplicate":
        payload["results"].append(payload["results"][0].copy())
    elif change == "null":
        payload["visuals"] = None
    elif change == "crop":
        visual["crop_image"] = "not-a-jpeg"
    elif change == "edges":
        visual["histogram"]["edges"] = [30, 20]
    elif change == "counts":
        visual["histogram"]["counts"] = [True]
    elif change == "surface":
        visual["surface"] = [[20, 21], [22]]
    else:
        visual["surface"][0][0] = float("nan")
    with pytest.raises(InvalidJointAnalysis):
        map_joint_analysis(payload)


def test_inspection_calls_private_joints_service_and_saves_gated_result(monkeypatch):
    import httpx
    import app.core.minio_client
    from app.modules.inspections import ai_service_config
    from app.modules.inspections.service import InspectionService
    from app.modules.inspections.severity_profile_service import InspectionSeverityProfileService

    monkeypatch.setenv("JOINTS_EXPERIMENTAL_ENABLED", "true")
    monkeypatch.setitem(ai_service_config.SERVICE_URL_MAP, "joints", "http://127.0.0.1:8005")
    monkeypatch.setattr(app.core.minio_client, "download_file", lambda _path: b"image")
    monkeypatch.setattr(InspectionSeverityProfileService, "prepare_analysis", lambda *_args: None)
    response = MagicMock()
    payload = sample_result()
    visual = {"crop_image": payload["images"]["det_image.jpg"], "histogram": {"edges": [20, 30], "counts": [4]}, "surface": [[20, 21], [29, 30]]}
    payload["visuals"] = {"Joint 1": visual}
    response.json.return_value = payload
    client = MagicMock()
    client.__enter__.return_value = client
    client.post.return_value = response
    monkeypatch.setattr(httpx, "Client", lambda **_kwargs: client)

    inspection_id = uuid4()
    inspection = SimpleNamespace(
        id=inspection_id, application_type="Cable Joints", report_details={"joint_review": {"analyzed_at": "old"}},
        status="IMAGE_UPLOADED", ticket_id=uuid4(), updated_at=None,
    )
    image = SimpleNamespace(
        id=uuid4(), file_name="image.jpg", storage_path="image.jpg", mime_type="image/jpeg"
    )
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(ai_service_key="joints")
    service = InspectionService(db)
    service.repository = MagicMock()
    service.repository.get_by_id.return_value = inspection
    service.repository.get_images_for_inspection.return_value = [image]
    monkeypatch.setattr(service, "_image_for_analysis", lambda *_args: image)
    monkeypatch.setattr(service, "_assert_image_change_allowed", lambda *_args: None)
    monkeypatch.setattr(service, "_assert_analysis_writable", lambda *_args: None)
    monkeypatch.setattr(service, "_sync_ticket_from_inspections", lambda *_args: None)
    monkeypatch.setattr(service, "_create_report_version", lambda *_args: None)

    result = service.analyze_inspection(inspection_id, "flir", {})

    assert client.post.call_args.args[0] == "http://127.0.0.1:8005/api/thermal/analyze/joint-detection"
    assert result["result"]["joint_analysis"]["findings"][0]["time_to_failure"]["status"] == "NOT_ESTIMABLE"
    assert inspection.report_details["joint_analysis"]["findings"][0]["visualization"] == visual
    assert inspection.report_details["joint_analysis"] == result["result"]["joint_analysis"]
    assert "joint_review" not in inspection.report_details
    assert inspection.status == "DRAFT"
    db.commit.assert_called()


def test_experimental_joints_are_disabled_by_default(monkeypatch):
    from fastapi import HTTPException
    from app.modules.inspections.service import InspectionService

    monkeypatch.delenv("JOINTS_EXPERIMENTAL_ENABLED", raising=False)
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(ai_service_key="joints")
    service = InspectionService(db)
    service.repository = MagicMock()
    service.repository.get_by_id.return_value = SimpleNamespace(application_type="Cable Joints")
    monkeypatch.setattr(service, "_assert_image_change_allowed", lambda *_args: None)
    monkeypatch.setattr(service, "_assert_analysis_writable", lambda *_args: None)
    with pytest.raises(HTTPException) as error:
        service.analyze_inspection(uuid4(), "flir", {})
    assert error.value.status_code == 403
    service.repository.get_images_for_inspection.assert_not_called()


def test_joint_review_requires_current_complete_results_and_persists(monkeypatch):
    from fastapi import HTTPException
    from app.modules.inspections.schemas import JointReviewRequest
    from app.modules.inspections.service import InspectionService

    analysis = map_joint_analysis(sample_result())
    inspection = SimpleNamespace(status="DRAFT", report_details=analysis, updated_at=None)
    db = MagicMock()
    service = InspectionService(db)
    service.repository = MagicMock()
    service.repository.get_by_id.return_value = inspection
    monkeypatch.setattr(service, "_assert_analysis_writable", lambda *_args: None)
    monkeypatch.setattr(service, "_create_report_version", lambda *_args: None)
    user = SimpleNamespace(id=uuid4())

    stale = JointReviewRequest(analyzed_at="old", findings=[{"location": "Joint 1", "decision": "confirmed"}])
    with pytest.raises(HTTPException) as error:
        service.submit_joint_review(uuid4(), stale, user)
    assert error.value.status_code == 409
    missing = JointReviewRequest(analyzed_at=analysis["analyzed_at"], findings=[{"location": "Other", "decision": "confirmed"}])
    with pytest.raises(HTTPException) as error:
        service.submit_joint_review(uuid4(), missing, user)
    assert error.value.status_code == 422
    duplicate = JointReviewRequest(analyzed_at=analysis["analyzed_at"], findings=[
        {"location": "Joint 1", "decision": "confirmed"},
        {"location": "Joint 1", "decision": "rejected"},
    ])
    with pytest.raises(HTTPException) as error:
        service.submit_joint_review(uuid4(), duplicate, user)
    assert error.value.status_code == 422
    inspection.status = "APPROVED"
    with pytest.raises(HTTPException) as error:
        service.submit_joint_review(uuid4(), duplicate, user)
    assert error.value.status_code == 409
    inspection.status = "DRAFT"
    valid = JointReviewRequest(analyzed_at=analysis["analyzed_at"], findings=[{
        "location": "Joint 1", "decision": "confirmed", "note": " verified "
    }])
    result = service.submit_joint_review(uuid4(), valid, user)
    assert result["reviewed_by"] == str(user.id)
    assert inspection.report_details["joint_review"]["findings"][0]["note"] == "verified"
    db.commit.assert_called_once()


def test_joint_report_cannot_be_submitted_even_if_recommendation_flag_is_missing():
    from fastapi import HTTPException
    from app.modules.inspections.service import InspectionService
    service = InspectionService(MagicMock())
    inspection = SimpleNamespace(report_details={"joint_analysis": {"findings": []}})
    with pytest.raises(HTTPException) as error:
        service._assert_recommendations_ready_for_submission(inspection, {})
    assert error.value.status_code == 409


def test_joint_review_is_backend_owned():
    saved = {"joint_review": {"reviewed_by": "trusted"}}
    result = merge_report_patch(saved, {"joint_review": {"reviewed_by": "forged"}})
    assert result == saved