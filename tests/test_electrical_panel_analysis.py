from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.modules.inspections.electrical_panel_analysis import (
    InvalidElectricalPanelAnalysis,
    map_electrical_panel_analysis,
)
from app.modules.inspections.thermal_report_data import merge_report_patch


def sample_result():
    return {
        "filename": "panel.jpg",
        "is_flir": True,
        "ambient_min_temp": 20,
        "components": [{
            "label": "Contactor",
            "confidence": 0.91,
            "max_temp": 45,
            "delta_t": 25,
            "health": "Corrective measures required ASAP",
        }],
    }


def test_panel_mapping_keeps_only_validated_fields_and_marks_advisory():
    result = map_electrical_panel_analysis(sample_result())
    analysis = result["electrical_panel_analysis"]
    finding = analysis["components"][0]
    assert result["image_type"] == "flir"
    assert finding["component_type"] == "Contactor"
    assert finding["classification_confidence"] == 0.91
    assert finding["delta_temperature_c"] == 25
    assert finding["model_advisory"] == "Action ASAP"
    assert "not approved maintenance recommendations" in analysis["notice"]


def test_panel_mapping_preserves_visual_results_and_rejects_bad_data():
    import base64

    image = base64.b64encode(b"\xff\xd8\xfftest\xff\xd9").decode("ascii")
    payload = sample_result()
    payload.update(original_image=image, annotated_image=image)
    payload["components"][0].update(
        min_temp=20,
        mean_temp=30,
        crop_image=image,
        histogram={"edges": list(range(21)), "counts": [2] * 20},
        surface=[[20, 25], [30, 35]],
    )
    result = map_electrical_panel_analysis(payload)["electrical_panel_analysis"]
    assert result["original_image"] == image
    component = result["components"][0]
    assert component["minimum_temperature_c"] == 20
    assert component["mean_temperature_c"] == 30
    assert component["crop_image"] == image
    assert component["surface"] == [[20, 25], [30, 35]]
    assert component["histogram"]["counts"] == [2] * 20

    payload["components"][0]["surface"] = [[float("nan")]]
    with pytest.raises(InvalidElectricalPanelAnalysis):
        map_electrical_panel_analysis(payload)
    payload["components"][0]["surface"] = [[20]]
    payload["components"][0]["crop_image"] = "not-base64"
    with pytest.raises(InvalidElectricalPanelAnalysis):
        map_electrical_panel_analysis(payload)


@pytest.mark.parametrize(
    "change",
    ["not_flir", "unknown_label", "invalid_temperature", "unknown_advisory"],
)
def test_panel_mapping_rejects_invalid_upstream_data(change):
    payload = sample_result()
    if change == "not_flir":
        payload["is_flir"] = False
    elif change == "unknown_label":
        payload["components"][0]["label"] = "Unknown"
    elif change == "invalid_temperature":
        payload["components"][0]["max_temp"] = float("nan")
    else:
        payload["components"][0]["health"] = "Unvalidated custom recommendation"
    with pytest.raises(InvalidElectricalPanelAnalysis):
        map_electrical_panel_analysis(payload)


@pytest.mark.parametrize(
    ("application_type", "image_type", "upstream_result", "expected_path"),
    [
        pytest.param("ELECTRICAL PANEL", "flir", sample_result(), "/predict", id="thermalnxg-panel"),
        pytest.param(
            "Electric motor",
            "optical",
            {"panels": []},
            "/api/electric/analyze/optical",
            id="existing-electric-route",
        ),
    ],
)
def test_electric_analysis_uses_panel_route_only_for_electrical_panel(
    monkeypatch, application_type, image_type, upstream_result, expected_path
):
    import app.core.minio_client
    from app.modules.inspections import ai_service_config
    from app.modules.inspections.service import InspectionService
    from app.modules.inspections.severity_profile_service import InspectionSeverityProfileService

    monkeypatch.setitem(ai_service_config.SERVICE_URL_MAP, "electric", "http://127.0.0.1:8003")
    monkeypatch.setattr(app.core.minio_client, "download_file", lambda _path: b"image")
    prepare_profile = MagicMock(return_value=None)
    monkeypatch.setattr(InspectionSeverityProfileService, "prepare_analysis", prepare_profile)
    response = MagicMock()
    response.json.return_value = upstream_result
    client = MagicMock()
    client.__enter__.return_value = client
    client.post.return_value = response
    monkeypatch.setattr("httpx.Client", lambda **_kwargs: client)

    inspection_id = uuid4()
    inspection = SimpleNamespace(
        id=inspection_id,
        application_type=application_type,
        report_details={},
        status="IMAGE_UPLOADED",
        ticket_id=uuid4(),
        asset_id=uuid4(),
        updated_at=None,
    )
    image = SimpleNamespace(
        id=uuid4(),
        file_name="panel.jpg",
        storage_path="panel.jpg",
        mime_type="image/jpeg",
    )
    db = MagicMock()
    db.scalar.return_value = SimpleNamespace(ai_service_key="electric")
    service = InspectionService(db)
    service.repository = MagicMock()
    service.repository.get_by_id.return_value = inspection
    service.repository.get_images_for_inspection.return_value = [image]
    monkeypatch.setattr(service, "_image_for_analysis", lambda *_args: image)
    monkeypatch.setattr(service, "_assert_image_change_allowed", lambda *_args: None)
    monkeypatch.setattr(service, "_assert_analysis_writable", lambda *_args: None)
    monkeypatch.setattr(service, "_sync_ticket_from_inspections", lambda *_args: None)
    monkeypatch.setattr(service, "_create_report_version", lambda *_args: None)

    result = service.analyze_inspection(inspection_id, image_type, {})

    assert client.post.call_args.args[0] == f"http://127.0.0.1:8003{expected_path}"
    if application_type == "ELECTRICAL PANEL":
        assert not prepare_profile.called
        assert result["result"]["electrical_panel_analysis"]["components"][0]["model_advisory"] == "Action ASAP"
        assert inspection.report_details["electrical_panel_analysis"] == result["result"]["electrical_panel_analysis"]
    else:
        prepare_profile.assert_called_once()
        assert result["result"]["panels"] == []
        assert "electrical_panel_analysis" not in result["result"]
    assert inspection.status == "DRAFT"
    db.commit.assert_called_once()


def test_client_cannot_replace_electrical_panel_analysis_or_review():
    saved = {
        "electrical_panel_analysis": {"components": [{"component_index": 0}]},
        "electrical_panel_review": {"reviewed_by": "trusted"},
    }
    submitted = {
        "electrical_panel_analysis": {"components": []},
        "electrical_panel_review": {"reviewed_by": "forged"},
        "additional_notes": "Checked",
    }
    merged = merge_report_patch(saved, submitted)
    assert merged["electrical_panel_analysis"] == saved["electrical_panel_analysis"]
    assert merged["electrical_panel_review"] == saved["electrical_panel_review"]
    assert merged["additional_notes"] == "Checked"


def test_application_type_creation_persists_ai_routing_fields(monkeypatch):
    from app.modules.configuration import service as configuration_service
    from app.modules.configuration.schemas import DropdownOptionCreate
    from app.modules.configuration.service import DropdownOptionService

    class FakeDropdownOption:
        def __init__(self, **values):
            self.__dict__.update(values)

    monkeypatch.setattr(configuration_service, "DropdownOption", FakeDropdownOption)
    monkeypatch.setattr(
        configuration_service,
        "model_to_audit_dict",
        lambda option: vars(option),
    )
    monkeypatch.setattr(
        configuration_service.TicketWorkflowRepository,
        "get_dropdown_option_by_value",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        configuration_service.TicketWorkflowRepository,
        "get_dropdown_option_by_sort_order",
        lambda *_args: None,
    )

    def create_option(_db, option):
        option.id = uuid4()
        option.version = 1
        return option

    monkeypatch.setattr(
        configuration_service.TicketWorkflowRepository,
        "create_dropdown_option",
        create_option,
    )
    monkeypatch.setattr(
        configuration_service.ConfigVersionService,
        "record_initial_version",
        lambda *_args: None,
    )
    db = MagicMock()
    service = DropdownOptionService(db)
    service.audit_service.save_log = MagicMock()

    result = service.create_option(
        "application_type",
        DropdownOptionCreate(
            value="ELECTRICAL PANEL",
            description="Electrical panel",
            sort_order=1,
            ai_service_key="electric",
            allowed_image_types="flir",
        ),
        SimpleNamespace(email="admin@example.com"),
    )

    assert result.ai_service_key == "electric"
    assert result.allowed_image_types == "flir"


def test_application_type_update_persists_ai_routing_fields(monkeypatch):
    from app.modules.configuration import service as configuration_service
    from app.modules.configuration.schemas import DropdownOptionUpdate
    from app.modules.configuration.service import DropdownOptionService

    option = SimpleNamespace(
        id=uuid4(),
        dropdown_key="application_type",
        value="ELECTRICAL PANEL",
        description="Electrical panel",
        sort_order=1,
        is_active=True,
        ai_service_key=None,
        allowed_image_types=None,
        version=1,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    monkeypatch.setattr(
        configuration_service.ConfigVersionService,
        "lock_entity_for_update",
        lambda *_args: option,
    )
    monkeypatch.setattr(
        configuration_service.ConfigVersionService,
        "ensure_baseline_for_existing",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        configuration_service.ConfigVersionService,
        "create_snapshot",
        classmethod(lambda _cls, *_args: {"value": option.value}),
    )
    monkeypatch.setattr(
        configuration_service.ConfigVersionService,
        "record_updated_version",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        configuration_service.TicketWorkflowRepository,
        "update_dropdown_option",
        lambda _db, current: current,
    )
    monkeypatch.setattr(
        configuration_service,
        "model_to_audit_dict",
        lambda current: vars(current),
    )
    db = MagicMock()
    service = DropdownOptionService(db)
    service.audit_service.save_log = MagicMock()

    result = service.update_option(
        "application_type",
        option.id,
        DropdownOptionUpdate(ai_service_key="electric", allowed_image_types="flir"),
        SimpleNamespace(email="admin@example.com"),
    )

    assert result.ai_service_key == "electric"
    assert result.allowed_image_types == "flir"


def test_image_type_storage_accepts_json_columns_and_legacy_values():
    import json
    from sqlalchemy import CheckConstraint, Column, Integer, MetaData, Table, create_engine, select, text
    from app.modules.configuration.models import DropdownOption
    from app.modules.inspections.service import InspectionService

    engine = create_engine("sqlite://")
    metadata = MetaData()
    options = Table(
        "options",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("image_types", DropdownOption.__table__.c.allowed_image_types.type),
        CheckConstraint("image_types IS NULL OR json_valid(image_types)"),
    )
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(options.insert(), [
            {"id": 1, "image_types": "flir"},
            {"id": 2, "image_types": "flir,optical"},
            {"id": 3, "image_types": '["optical", "flir"]'},
            {"id": 4, "image_types": None},
        ])
        connection.execute(options.update().where(options.c.id == 1).values(image_types="optical"))
        raw = connection.execute(text("SELECT image_types FROM options ORDER BY id")).scalars().all()
        assert [json.loads(value) if value is not None else None for value in raw] == [
            ["optical"], ["flir", "optical"], ["optical", "flir"], None,
        ]
        values = connection.execute(select(options.c.image_types).order_by(options.c.id)).scalars().all()
        assert [InspectionService._parse_allowed_image_types(value) for value in values] == [
            ["optical"], ["flir", "optical"], ["optical", "flir"], [],
        ]


def test_electrical_report_submission_requires_current_complete_review():
    from fastapi import HTTPException
    from app.modules.inspections.service import InspectionService

    service = InspectionService(MagicMock())
    inspection = SimpleNamespace(
        report_details={
            "analyzed_at": "run-1",
            "electrical_panel_analysis": {"components": [{"component_index": 0}]},
        },
        asset_id=uuid4(),
    )
    with pytest.raises(HTTPException) as error:
        service._assert_recommendations_ready_for_submission(inspection, {})
    assert error.value.status_code == 409

    inspection.report_details["electrical_panel_review"] = {
        "analyzed_at": "run-1",
        "findings": [{"component_index": 0}],
    }
    service._assert_recommendations_ready_for_submission(inspection, {})


def test_electrical_panel_review_validates_and_persists_every_component(monkeypatch):
    from fastapi import HTTPException
    from app.modules.inspections.schemas import ElectricalPanelReviewRequest
    from app.modules.inspections.service import InspectionService

    analysis = map_electrical_panel_analysis(sample_result())
    inspection = SimpleNamespace(
        status="DRAFT",
        report_details=analysis,
        updated_at=None,
    )
    db = MagicMock()
    service = InspectionService(db)
    service.repository = MagicMock()
    service.repository.get_by_id.return_value = inspection
    monkeypatch.setattr(service, "_assert_analysis_writable", lambda *_args: None)
    monkeypatch.setattr(service, "_create_report_version", lambda *_args: None)
    user = SimpleNamespace(id=uuid4())

    invalid = ElectricalPanelReviewRequest(
        analyzed_at=analysis["analyzed_at"],
        findings=[{
            "component_index": 0,
            "decision": "corrected",
            "component_type": "Contactor",
        }],
    )
    with pytest.raises(HTTPException) as error:
        service.submit_electrical_panel_review(uuid4(), invalid, user)
    assert error.value.status_code == 422

    valid = ElectricalPanelReviewRequest(
        analyzed_at=analysis["analyzed_at"],
        findings=[{
            "component_index": 0,
            "decision": "confirmed",
            "component_type": "Contactor",
            "note": " verified ",
        }],
    )
    result = service.submit_electrical_panel_review(uuid4(), valid, user)
    assert result["findings"][0]["note"] == "verified"
    assert inspection.report_details["electrical_panel_review"] == result
    db.commit.assert_called_once()
