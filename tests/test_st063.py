from io import BytesIO
from types import SimpleNamespace as Obj
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from app.modules.inspections.capture import save_pair, select_capture
from app.modules.inspections.camera_ingestion import read_pair, verified_upload
from PIL import Image
from hashlib import sha256

buffer = BytesIO()
Image.new("RGB", (5, 5)).save(buffer, format="JPEG")
RGB = buffer.getvalue()
IR = RGB[:2] + b"\xff\xe1\x00\x0cFLIR\x00abcde" + RGB[2:]


@pytest.fixture(autouse=True)
def tag_options(monkeypatch):
    from app.modules.inspections import capture_tags
    monkeypatch.setattr(capture_tags, "check_assignment", lambda *_: None)
    monkeypatch.setattr(capture_tags, "options", lambda *_: {
        "pins": [{"id": "1", "label": "SLD"}], "components": []})


def photo(data):
    return Obj(filename="camera.jpg", file=BytesIO(data), content_type="image/jpeg")


@pytest.mark.parametrize("a,b", [(RGB, IR), (IR, IR), (IR, b""), (b"", RGB)])
def test_wrong_role_or_empty(a, b):
    with pytest.raises(HTTPException):
        read_pair(photo(a), photo(b))


def setup_pair(replace=False):
    service = Mock()
    inspection = Obj(asset_id=3, status="PENDING", ticket_id=4, report_details=None)
    service.repository.get_by_id.return_value = inspection
    service.repository.get_images_for_inspection.return_value = [Obj(id=4)] if replace else []
    items = []
    def record(**kw):
        items.append(Obj(**kw, created_at=len(items)))
        return items[-1]
    kwargs = dict(service=service, inspection_id=2, user=Obj(id=9),
                  originals=read_pair(photo(IR), photo(RGB)),
                  readings={"asset_confirmed":True,"warning_acknowledged":True,"ambient_c": -1, "current_a": 0, "pin_id": "1",
                            "owner_id": "9", "asset_id": "3", "request_id": "pair",
                            "previous_ids": ["4"] if replace else [],
                            "flir_sha256": sha256(IR).hexdigest(), "optical_sha256": sha256(RGB).hexdigest()}, replace=replace,
                  upload=Mock(), remove=Mock(), record=record, parent_type="inspections", now=1)
    return service, items, kwargs


@pytest.mark.parametrize("replace", [True, False])
def test_save_originals(replace):
    service, items, kw = setup_pair(replace)
    save_pair(**kw)
    assert [c.kwargs["file_object"].getvalue() for c in kw["upload"].call_args_list] == [IR, RGB]
    assert all(i.parent_id == 2 and i.capture_context["current_a"] == 0 for i in items)
    assert select_capture(items, "flir") is items[0]
    assert select_capture(items, "optical") is items[1]
    assert select_capture([Obj(created_at=1)], "flir") is None
    with pytest.raises(HTTPException):
        select_capture(items[1:], "flir")
    service.db.commit.assert_called_once()
    assert service.repository.get_by_id.return_value.status == "IMAGE_UPLOADED"


@pytest.mark.parametrize("failure", ["missing", "locked", "conflict", "storage"])
def test_abort(failure):
    service, items, kw = setup_pair()
    if failure == "missing":
        service.repository.get_by_id.return_value = None
    elif failure == "locked":
        service.repository.get_by_id.return_value.status = "APPROVED"
    elif failure == "conflict":
        kw["replace"] = True
    else:
        kw["upload"].side_effect = [None, OSError()]
    with pytest.raises(OSError if failure == "storage" else HTTPException):
        save_pair(**kw)
    service.db.commit.assert_not_called()
    if failure == "storage":
        service.db.rollback.assert_called_once()
        kw["remove"].assert_called_once_with(items[0].storage_path)
    else:
        kw["upload"].assert_not_called()


@pytest.mark.parametrize("field", ["pin_id", "component_id", "asset_id", "owner_id",
                                   "flir_sha256", "optical_sha256", "previous_ids"])
def test_bad_context(field):
    service, items, kw = setup_pair()
    kw["readings"][field] = "bad"
    with pytest.raises(HTTPException):
        save_pair(**kw)
    kw["upload"].assert_not_called()


def test_replay():
    service, items, kw = setup_pair()
    service.repository.get_images_for_inspection.return_value = [
        Obj(capture_context={"pair_id": "pair", "role": role, "pin_id": "1", "ambient_c": -1, "current_a": 0}, uploaded_by=9,
            scan_sha256=sha256(data).hexdigest()) for role, _, _, data in kw["originals"]]
    save_pair(**kw)
    kw["readings"]["current_a"] = 17
    with pytest.raises(HTTPException, match="different tags"):
        save_pair(**kw)
    kw["upload"].assert_not_called()


@pytest.mark.parametrize("corrupt", [True, False])
def test_verify(monkeypatch, corrupt):
    from app.core import minio_client as storage
    remove = Mock()
    monkeypatch.setattr(storage, "upload_file", Mock())
    monkeypatch.setattr(storage, "download_file", Mock(return_value=b"x" if corrupt else RGB))
    monkeypatch.setattr(storage, "delete_file", remove)
    def send():
        verified_upload(file_object=BytesIO(RGB), object_name="p", content_type="image/jpeg", file_size=len(RGB))
    if corrupt:
        with pytest.raises(HTTPException):
            send()
        remove.assert_called_once_with("p")
    else:
        send()
        remove.assert_not_called()
