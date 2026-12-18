from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
from datetime import datetime
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest


@pytest.mark.parametrize("method,code", [("POST", 201), ("PUT", 200)])
def test_pair_contract(monkeypatch, method, code):
    from app.modules.inspections import router as routes, capture
    app = FastAPI()
    app.include_router(routes.router)
    path = "/api/inspections/{inspection_id}/image-pair"
    assert set(app.openapi()["paths"][path]) == {"post", "put"}
    route = next(r for r in routes.router.routes if r.path == path and method in r.methods)
    assert routes.enforce_record_scope in [dep.call for dep in route.dependant.dependencies]
    for dep in route.dependant.dependencies:
        app.dependency_overrides[dep.call] = lambda: SimpleNamespace(id=uuid4())
    scan = AsyncMock()
    monkeypatch.setattr(routes, "validate_and_scan_upload", scan)
    iid = uuid4()
    save = Mock(return_value=dict(id=iid, inspection_number="I1", ticket_id=uuid4(),
        asset_id=uuid4(), application_type="Electrical", status="IMAGE_UPLOADED",
        severity_profile_assignment_locked=False, created_at=datetime.now()))
    monkeypatch.setattr(capture, "save_pair", save)
    url = path.format(inspection_id=iid)
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="JPEG")
    rgb = buf.getvalue()
    ir = rgb[:2] + b"\xff\xe1\x00\x0cFLIR\x00abcde" + rgb[2:]
    files = {"thermal": ("ir.jpg", ir, "image/jpeg"), "visual": ("v.jpg", rgb, "image/jpeg")}
    form = {field: str(uuid4()) for field in ["owner_id", "asset_id", "request_id", "pin_id"]}
    form.update(flir_sha256="1"*64, optical_sha256="2"*64)
    if method == "PUT":
        form["previous_ids"] = [str(uuid4()), str(uuid4())]
    with TestClient(app) as client:
        assert client.request(method, url, data=form, files={"thermal": files["thermal"]}).status_code == 422
        assert client.request(method, url, files=files, data={**form, "current_a": "-1"}).status_code == 422
        result = client.request(method, url, files=files, data={**form, "ambient_c": "31", "load_percent": "0"})
        assert result.status_code == code, result.text
        assert scan.await_count == 2
        assert save.call_args.args[4]["ambient_c"] == 31 and save.call_args.args[4]["load_percent"] == 0
        assert save.call_args.args[5] == (method == "PUT")
        form.pop("pin_id")
        assert client.request(method, url, files=files, data=form).status_code == code
        assert save.call_args.args[4]["pin_id"] is None


def test_analysis_and_response_use_explicit_role():
    from app.modules.inspections.service import InspectionService
    service = InspectionService(Mock())
    pair = str(uuid4())
    def item(role):
        return SimpleNamespace(id=uuid4(), file_name="camera.jpg", mime_type="image/jpeg",
            file_size=100, storage_url="test", uploaded_by=uuid4(), created_at=datetime.now(),
            capture_context=dict(pair_id=pair, role=role, current_a=0))
    thermal, visual = item("flir"), item("optical")
    assert service._image_for_analysis([thermal, visual], "flir") is thermal
    assert service._image_for_analysis([thermal, visual], "optical") is visual
    assert service._to_image_response(thermal).capture_context.current_a == 0


def test_location_options():
    import app.modules.assets_configuration.models
    from app.modules.inspections.capture_tags import options, resolve_tags
    from sqlalchemy.dialects import mysql
    db = Mock()
    db.execute.side_effect = [Mock(), [(1, "Plant", "SITE_MAP", .5, .2)], [(2, "Fuse", "F")]]
    choices = options(db, SimpleNamespace(asset_id=uuid4(), ticket_id=uuid4(), application_type="Electrical"))
    for call in db.execute.call_args_list:
        assert str(call.args[0].compile(dialect=mysql.dialect()))
    tags = {"component_id":"2", "pin_id":"1"}
    resolve_tags(choices, tags)
    assert "Fuse" in tags["component_name"] and "Plant" in tags["pin_name"]
    with pytest.raises(Exception):
        resolve_tags(choices, {"component_label":"orphan", "pin_id":"1"})

def test_optional_location_still_validates_tags():
    from app.modules.inspections.capture_tags import resolve_tags, options
    from fastapi import HTTPException
    choices = {"pins": [], "components": []}
    resolve_tags(choices, {"pin_id": None})
    with pytest.raises(HTTPException) as err:
        resolve_tags(choices, {"pin_id": str(uuid4())})
    assert err.value.status_code == 409
    db = Mock()
    db.execute.return_value.scalar_one_or_none.return_value = None
    with pytest.raises(HTTPException) as err:
        options(db, SimpleNamespace(asset_id=uuid4(), ticket_id=uuid4()))
    assert err.value.status_code == 409
