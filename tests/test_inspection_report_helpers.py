import base64
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from app.core.exceptions import (
    MalwareDetectedException,
    MalwareScanServiceUnavailableException,
)
from app.modules.inspections import service as inspection_service
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket


def _service(db=None):
    service = inspection_service.InspectionService.__new__(
        inspection_service.InspectionService
    )
    service.db = db
    return service


@pytest.mark.parametrize(
    ("failure", "status_code"),
    [
        (MalwareDetectedException("signature.png", "test threat"), 422),
        (ValueError("too large"), 422),
        (MalwareScanServiceUnavailableException(), 503),
    ],
)
def test_signature_malware_scan_fails_closed(monkeypatch, failure, status_code):
    monkeypatch.setattr(
        inspection_service.settings, "MALWARE_SCAN_FAILURE_POLICY", "closed"
    )
    monkeypatch.setattr(
        inspection_service.scanner,
        "scan_bytes",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(failure),
    )

    with pytest.raises(HTTPException) as error:
        _service()._scan_signature_bytes(b"image-bytes", "signature.png")

    assert error.value.status_code == status_code


def test_signature_malware_scan_can_follow_explicit_open_policy(monkeypatch):
    warnings = []
    monkeypatch.setattr(
        inspection_service.settings, "MALWARE_SCAN_FAILURE_POLICY", " OPEN "
    )
    monkeypatch.setattr(
        inspection_service.scanner,
        "scan_bytes",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            MalwareScanServiceUnavailableException()
        ),
    )
    monkeypatch.setattr(
        inspection_service.logger,
        "warning",
        lambda message, *args: warnings.append((message, args)),
    )

    _service()._scan_signature_bytes(b"image-bytes", "signature.png")

    assert warnings[0][1] == ("signature.png",)


@pytest.mark.parametrize(
    ("signature", "message"),
    [
        (None, "A signature is required"),
        (SimpleNamespace(method="typed", text=" A "), "Type your name"),
        (SimpleNamespace(method="typed", text="x" * 81), "80 characters or less"),
        (SimpleNamespace(method="other"), "Choose type, draw, or upload"),
        (
            SimpleNamespace(method="drawn", image_data="not-an-image"),
            "Draw or upload a signature image",
        ),
        (
            SimpleNamespace(method="uploaded", image_data="data:image/gif;base64,QQ=="),
            "must be a PNG or JPEG",
        ),
        (
            SimpleNamespace(method="drawn", image_data="data:image/png;base64,%%%"),
            "Draw or upload a signature image",
        ),
    ],
)
def test_signature_normalization_rejects_invalid_input(signature, message):
    with pytest.raises(HTTPException, match=message):
        _service()._normalize_signature(signature, "Sam Engineer", uuid4())


@pytest.mark.parametrize(
    ("method", "mime", "extension"),
    [
        ("drawn", "image/png", "png"),
        ("uploaded", "image/jpeg", "jpg"),
    ],
)
def test_signature_normalization_validates_scans_and_stores_image(
    monkeypatch, method, mime, extension
):
    raw = b"signature image bytes"
    image = f"data:{mime};base64,{base64.b64encode(raw).decode()}"
    calls = []
    monkeypatch.setattr(
        inspection_service,
        "validate_upload_bytes",
        lambda db, **kwargs: calls.append(("validate", db, kwargs)),
    )
    monkeypatch.setattr(
        inspection_service.scanner,
        "scan_bytes",
        lambda content, **kwargs: calls.append(("scan", content, kwargs)),
    )
    monkeypatch.setattr(
        inspection_service,
        "minio_upload",
        lambda **kwargs: calls.append(("store", kwargs)),
    )
    service = _service(db="session")
    inspection_id = uuid4()

    result = service._normalize_signature(
        SimpleNamespace(method=method, image_data=image),
        "Sam Engineer",
        inspection_id,
    )

    assert result["method"] == method
    assert result["signed_by"] == "Sam Engineer"
    assert result["image_key"].startswith(
        f"inspections/{inspection_id}/signatures/"
    )
    assert result["image_key"].endswith(f".{extension}")
    assert calls[0][0] == "validate"
    assert calls[0][2]["file_name"] == f"signature.{extension}"
    assert calls[1] == ("scan", raw, {"file_name": f"signature.{extension}"})
    assert calls[2][0] == "store"
    assert calls[2][1]["file_size"] == len(raw)


@pytest.mark.parametrize(
    ("site_timezone", "override_timezone", "expected"),
    [
        (
            "America/Los_Angeles",
            None,
            datetime(2025, 12, 31, 17, 0, tzinfo=ZoneInfo("America/Los_Angeles")),
        ),
        ("America/Los_Angeles", "Asia/Kolkata", datetime(
            2026, 1, 1, 6, 30, tzinfo=ZoneInfo("Asia/Kolkata")
        )),
    ],
)
def test_report_time_uses_site_timezone_or_explicit_override(
    site_timezone, override_timezone, expected
):
    ticket = SimpleNamespace(site_id=uuid4())
    site = SimpleNamespace(timezone=site_timezone)

    class DbStub:
        def get(self, model, _identifier):
            return ticket if model is Ticket else site

    inspection = SimpleNamespace(ticket_id=uuid4())
    result = _service(DbStub())._report_time(
        inspection,
        datetime(2026, 1, 1, 1, 0),
        timezone_name=override_timezone,
    )

    assert result == expected


def test_report_time_defaults_to_utc_without_ticket_or_site():
    class DbStub:
        def get(self, _model, _identifier):
            return None

    result = _service(DbStub())._report_time(
        SimpleNamespace(ticket_id=None),
        datetime(2026, 1, 1, 1, 0),
    )

    assert result == datetime(2026, 1, 1, 1, 0, tzinfo=ZoneInfo("UTC"))
