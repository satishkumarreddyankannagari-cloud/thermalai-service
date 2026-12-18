"""Exercise multipart, SQLAlchemy inserts, pair replay and replacement in SQLite."""
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


def test_capture_roundtrip(monkeypatch):
    import app.modules.assets_configuration.models
    from app.modules.inspections import router as routes, service, capture_tags
    from app.modules.inspections.models import Inspection
    from app.modules.files.models import FileMaster
    from app.modules.tickets.models import Ticket
    from app.core import minio_client, access
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        # Only the columns of the three participating tables are needed here.
        for model in (Inspection, Ticket, FileMaster):
            cols = [f'"{c.name}" {c.type.compile(engine.dialect)}' + (" PRIMARY KEY" if c.primary_key else "")
                    for c in model.__table__.columns]
            conn.exec_driver_sql(f'CREATE TABLE "{model.__tablename__}" ({", ".join(cols)})')
    owner, asset, iid, tid, pin = [uuid4() for _ in range(5)]
    now = datetime.now()
    db = Session(engine, autoflush=False)
    db.add(Ticket(id=tid, ticket_number="T", status="SITE_VISITED", title="Site",
                  assigned_site_engineer_id=owner, created_at=now, is_deleted=False))
    db.add(Inspection(id=iid, ticket_id=tid, asset_id=asset, status="PENDING", inspection_number="I",
                      application_type="Electrical", created_at=now, is_deleted=False))
    db.commit()
    api = FastAPI()
    api.include_router(routes.router)
    path = "/api/inspections/{inspection_id}/image-pair"
    for route in routes.router.routes:
        if route.path == path:
            for dep in route.dependant.dependencies:
                api.dependency_overrides[dep.call] = (lambda: db) if dep.call == routes.get_db else (lambda: SimpleNamespace(id=owner))
    monkeypatch.setattr(routes, "validate_and_scan_upload", AsyncMock())
    monkeypatch.setattr(access, "can_view_all", lambda *_: False)
    monkeypatch.setattr(capture_tags, "options", lambda *_: {"pins":[{"id":str(pin),"label":"Panel"}],"components":[]})
    monkeypatch.setattr(service.InspectionService, "_asset_name_code", lambda *_: ("Panel", "P"))
    for name in ("_assert_no_pending_revisit", "_assert_analysis_writable"):
        monkeypatch.setattr(service.InspectionService, name, lambda *_: None)
    monkeypatch.setattr(service.InspectionSeverityProfileService, "is_assignment_locked", lambda *_: False)
    monkeypatch.setattr(service, "assemble_report_auto_sections", lambda *_: {})
    objects = {}
    monkeypatch.setattr(minio_client, "upload_file", lambda **kw: objects.update({kw["object_name"]: kw["file_object"].read()}))
    monkeypatch.setattr(minio_client, "download_file", objects.__getitem__)
    monkeypatch.setattr(minio_client, "delete_file", objects.pop)
    buf = BytesIO()
    Image.new("RGB", (8, 8)).save(buf, format="JPEG")
    rgb = buf.getvalue()
    ir = rgb[:2] + b"\xff\xe1\x00\x0cFLIR\x00abcde" + rgb[2:]
    files = {"thermal": ("ir.jpg", ir, "image/jpeg"), "visual": ("v.jpg", rgb, "image/jpeg")}
    form = dict(owner_id=str(owner), asset_id=str(asset), request_id=str(uuid4()), pin_id=str(pin),
                flir_sha256=sha256(ir).hexdigest(), optical_sha256=sha256(rgb).hexdigest(),
                ambient_c="32.5", current_a="0", load_percent="75")
    url = path.format(inspection_id=iid)
    with TestClient(api) as client:
        form["asset_confirmed"] = "true"
        warning = client.post(url, files=files, data=form)
        assert warning.status_code == 409 and not objects
        assert warning.json()["detail"].startswith("Pair review required:")
        form["warning_acknowledged"] = "true"
        result = client.post(url, files=files, data=form)
        assert result.status_code == 201, result.text
        previous = [row["id"] for row in result.json()["images"]]
        assert len(previous) == 2 and set(objects.values()) == {ir, rgb}
        db.expire_all()
        repo = service.InspectionService(db).repository
        assert tid in {row.id for row in repo.get_inspection_tickets()}
        assert all(f.capture_context["current_a"] == 0 for f in repo.get_images_for_inspection(iid))
        assert all(f.capture_context["warning_acknowledged"] for f in repo.get_images_for_inspection(iid))
        replay = client.post(url, files=files, data=form)
        assert replay.status_code == 201 and len(objects) == 2
        assert client.post(url, files=files, data={**form, "ambient_c":"55"}).status_code == 409
        update = dict(form, request_id=str(uuid4()), previous_ids=previous, ambient_c="34")
        response = client.put(url, files=files, data=update)
        assert response.status_code == 200, response.text
        assert len(response.json()["images"]) == 2
        assert all(row["capture_context"]["ambient_c"] == 34 for row in response.json()["images"])
        assert client.put(url, files=files, data=dict(update,request_id=str(uuid4()))).status_code == 409
        db.get(Ticket, tid).assigned_site_engineer_id = uuid4()
        db.commit()
        assert client.put(url, files=files, data=update).status_code == 403
    db.close()
    engine.dispose()
