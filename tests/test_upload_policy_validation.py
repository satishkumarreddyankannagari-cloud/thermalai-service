import asyncio
import zipfile
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from starlette.datastructures import Headers

from app.modules.competencies.service import CompetencyService
from app.modules.upload_policies import service
from app.modules.upload_policies.models import UploadPolicy
from app.modules.upload_policies.schemas import UploadPolicyUpdate


@pytest.fixture
def png_policy(monkeypatch):
    policy = SimpleNamespace(max_size_mb=1, allowed_extensions=[".png"])
    monkeypatch.setattr(service, "get_upload_policy", lambda _db, _category: policy)
    return policy


@pytest.fixture
def policy_db():
    engine = create_engine("sqlite://")
    UploadPolicy.__table__.create(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def make_upload(
    filename: str,
    content: bytes,
    content_type: str = "image/png",
    size: int | None = None,
) -> UploadFile:
    return UploadFile(
        filename=filename,
        file=BytesIO(content),
        size=size,
        headers=Headers({"content-type": content_type}),
    )


def test_validate_upload_accepts_configured_extension_and_signature(png_policy):
    del png_policy
    upload = make_upload("inspection.png", b"\x89PNG\r\n\x1a\nimage-data")

    policy = service.validate_upload(object(), upload, "INSPECTION_IMAGE")

    assert policy.allowed_extensions == [".png"]


def test_validate_upload_bytes_checks_real_content_with_configured_policy(png_policy):
    del png_policy

    policy = service.validate_upload_bytes(
        object(),
        file_name="inspection.png",
        content_type="image/x-png",
        content=b"\x89PNG\r\n\x1a\nimage-data",
        category_key="INSPECTION_IMAGE",
    )

    assert policy.allowed_extensions == [".png"]


@pytest.mark.parametrize(
    ("filename", "content", "content_type"),
    [
        ("inspection.jpg", b"\xff\xd8\xffimage-data", "image/jpeg"),
        ("inspection.png", b"\x89PNG\r\n\x1a\nimage-data", "image/jpeg"),
        ("inspection.png", b"not-a-png", "image/png"),
    ],
)
def test_validate_upload_rejects_disallowed_extension_mime_or_signature(
    png_policy, filename, content, content_type
):
    del png_policy
    upload = make_upload(filename, content, content_type)

    with pytest.raises(HTTPException) as error:
        service.validate_upload(object(), upload, "INSPECTION_IMAGE")

    assert error.value.status_code == 415


def test_validate_upload_enforces_configured_maximum_size(png_policy):
    del png_policy
    upload = make_upload(
        "inspection.png",
        b"\x89PNG\r\n\x1a\n",
        size=1024 * 1024 + 1,
    )

    with pytest.raises(HTTPException) as error:
        service.validate_upload(object(), upload, "INSPECTION_IMAGE")

    assert error.value.status_code == 413


@pytest.mark.parametrize(
    ("filename", "content", "content_type"),
    [
        ("report.pdf", b"%PDF-1.7\nreport", "application/pdf"),
        ("logo.svg", b"<?xml version='1.0'?><svg></svg>", "image/svg+xml"),
        ("rows.csv", b"asset_id,name\n1,Camera", "text/csv"),
        ("photo.jpg", b"\xff\xd8\xffimage", "image/jpg"),
        ("scan.tif", b"II*\x00image", "image/tiff"),
    ],
)
def test_validate_upload_accepts_supported_file_signatures(
    monkeypatch, filename, content, content_type
):
    extension = "." + filename.rsplit(".", 1)[1]
    monkeypatch.setattr(
        service,
        "get_upload_policy",
        lambda _db, _category: SimpleNamespace(
            max_size_mb=1, allowed_extensions=[extension]
        ),
    )
    upload = make_upload(filename, content, content_type)

    policy = service.validate_upload(object(), upload, "TICKET_ATTACHMENT")

    assert policy.allowed_extensions == [extension]
    assert upload.file.tell() == 0


@pytest.mark.parametrize(
    ("filename", "content", "content_type"),
    [
        ("anim.gif", b"GIF89aimage", "image/gif"),
        ("photo.webp", b"RIFF0000WEBPdata", "image/webp"),
        ("scan.bmp", b"BMimage", "image/bmp"),
        ("icon.ico", b"\x00\x00\x01\x00icon", "image/vnd.microsoft.icon"),
        ("photo.avif", b"0000ftypavifdata", "image/avif"),
        ("legacy.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1data", "application/msword"),
    ],
)
def test_validate_upload_accepts_additional_signatures(
    monkeypatch, filename, content, content_type
):
    extension = "." + filename.rsplit(".", 1)[1]
    monkeypatch.setattr(
        service,
        "get_upload_policy",
        lambda _db, _category: SimpleNamespace(
            max_size_mb=1, allowed_extensions=[extension]
        ),
    )
    upload = make_upload(filename, content, content_type)

    service.validate_upload(object(), upload, "TICKET_ATTACHMENT")

    assert upload.file.tell() == 0


def test_validate_upload_accepts_docx_only_with_required_zip_member(monkeypatch):
    monkeypatch.setattr(
        service,
        "get_upload_policy",
        lambda _db, _category: SimpleNamespace(
            max_size_mb=1, allowed_extensions=[".docx"]
        ),
    )
    content = BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("word/document.xml", "<document />")
    upload = make_upload(
        "report.docx",
        content.getvalue(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    service.validate_upload(object(), upload, "CONTRACT_DOCUMENT")

    assert upload.file.tell() == 0


@pytest.mark.parametrize(
    ("filename", "member", "content_type"),
    [
        ("report.xls", "xl/workbook.xml", "application/vnd.ms-excel"),
        (
            "report.xlsx",
            "xl/workbook.xml",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    ],
)
def test_validate_upload_accepts_excel_archive_signature(
    monkeypatch, filename, member, content_type
):
    extension = "." + filename.rsplit(".", 1)[1]
    monkeypatch.setattr(
        service,
        "get_upload_policy",
        lambda _db, _category: SimpleNamespace(
            max_size_mb=1, allowed_extensions=[extension]
        ),
    )
    content = BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr(member, "<workbook />")
    upload = make_upload(filename, content.getvalue(), content_type)

    service.validate_upload(object(), upload, "TICKET_ATTACHMENT")

    assert upload.file.tell() == 0


@pytest.mark.parametrize(
    ("filename", "content", "content_type", "status_code"),
    [
        ("report.pdf", b"", "application/pdf", 400),
        ("report.docx", b"PKnot-a-zip", "application/zip", 415),
        ("vector.svg", b"<html>not svg</html>", "image/svg+xml", 415),
        ("rows.csv", b"asset\x00name", "text/csv", 415),
    ],
)
def test_validate_upload_rejects_empty_or_mismatched_contents(
    monkeypatch, filename, content, content_type, status_code
):
    extension = "." + filename.rsplit(".", 1)[1]
    monkeypatch.setattr(
        service,
        "get_upload_policy",
        lambda _db, _category: SimpleNamespace(
            max_size_mb=1, allowed_extensions=[extension]
        ),
    )
    upload = make_upload(filename, content, content_type)

    with pytest.raises(HTTPException) as error:
        service.validate_upload(object(), upload, "TICKET_ATTACHMENT")

    assert error.value.status_code == status_code


def test_validate_and_scan_upload_uses_configured_limit_and_fails_closed(
    monkeypatch, png_policy
):
    del png_policy
    upload = make_upload("inspection.png", b"\x89PNG\r\n\x1a\nimage-data")
    scan_upload_file = AsyncMock()
    monkeypatch.setattr(
        "app.common.malware.malware_scanner.scanner.scan_upload_file",
        scan_upload_file,
    )

    asyncio.run(
        service.validate_and_scan_upload(
            object(), upload, "INSPECTION_IMAGE"
        )
    )

    scan_upload_file.assert_awaited_once_with(
        upload,
        max_size_bytes=1024 * 1024,
        fail_closed=True,
    )


def test_certificate_validator_returns_mime_type_after_policy_validation(
    monkeypatch,
):
    monkeypatch.setattr(
        "app.modules.competencies.service.validate_upload_bytes",
        lambda *_args, **_kwargs: None,
    )
    competency_service = CompetencyService.__new__(CompetencyService)
    competency_service.db = object()

    mime_type = competency_service._validate_certificate(
        "certificate.pdf",
        "application/pdf",
        b"%PDF-1.7\ncertificate",
    )

    assert mime_type == "application/pdf"


def test_seed_defaults_caps_sizes_and_preserves_existing_policy(
    policy_db, monkeypatch
):
    monkeypatch.setattr(service.settings, "UPLOAD_MAX_ALLOWED_MB", 10)
    existing = UploadPolicy(
        id=uuid4(),
        category_key="ASSET_PHOTO",
        max_size_mb=100,
        allowed_extensions=[".png"],
        allowed_mime_types=["image/png"],
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
    )
    policy_db.add(existing)
    policy_db.commit()

    service.seed_default_upload_policies(policy_db)

    rows = policy_db.scalars(select(UploadPolicy)).all()
    by_category = {row.category_key: row for row in rows}
    assert len(rows) == len(service.DEFAULT_POLICIES)
    assert by_category["ASSET_PHOTO"].max_size_mb == 10
    assert by_category["ASSET_PHOTO"].allowed_extensions == [".png"]
    assert all(row.max_size_mb <= 10 for row in rows)

    service.seed_default_upload_policies(policy_db)
    assert len(policy_db.scalars(select(UploadPolicy)).all()) == len(
        service.DEFAULT_POLICIES
    )


def test_upload_policy_lookup_reports_uninitialized_category(policy_db):
    with pytest.raises(HTTPException) as error:
        service.get_upload_policy(policy_db, "INSPECTION_IMAGE")

    assert error.value.status_code == 503


def test_upload_policy_list_is_ordered_and_returns_supported_extensions(policy_db):
    service.seed_default_upload_policies(policy_db)

    policies = service.list_upload_policies(policy_db)

    assert [policy.category_key for policy in policies] == sorted(
        service.DEFAULT_POLICIES
    )
    asset_photo = next(policy for policy in policies if policy.category_key == "ASSET_PHOTO")
    assert asset_photo.label == "Asset photos"
    assert asset_photo.supported_extensions == [
        ".jpeg",
        ".jpg",
        ".png",
        ".webp",
    ]


def test_update_upload_policy_persists_allowed_extensions_and_audit_user(policy_db):
    policy = UploadPolicy(
        id=uuid4(),
        category_key="ASSET_PHOTO",
        max_size_mb=5,
        allowed_extensions=[".jpg"],
        allowed_mime_types=["image/jpeg"],
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
    )
    policy_db.add(policy)
    policy_db.commit()
    actor = SimpleNamespace(id=uuid4())

    response = service.update_upload_policy(
        policy_db,
        "ASSET_PHOTO",
        UploadPolicyUpdate(max_size_mb=2, allowed_extensions=[".png", ".jpg"]),
        actor,
    )

    assert response.max_size_mb == 2
    assert response.allowed_extensions == [".png", ".jpg"]
    assert response.allowed_mime_types == ["image/jpeg", "image/png"]
    assert response.supported_extensions == [".jpeg", ".jpg", ".png", ".webp"]
    assert policy.updated_by == actor.id
    assert service.get_upload_policy(policy_db, "ASSET_PHOTO").id == policy.id


@pytest.mark.parametrize(
    ("category", "maximum", "extensions", "status", "host_limit"),
    [
        ("UNKNOWN", 1, [".pdf"], 404, 50),
        ("ASSET_PHOTO", 2, [".png"], 422, 1),
        ("ASSET_PHOTO", 1, [".pdf"], 422, 50),
    ],
)
def test_update_upload_policy_rejects_missing_or_unsafe_settings(
    policy_db, monkeypatch, category, maximum, extensions, status, host_limit
):
    monkeypatch.setattr(service.settings, "UPLOAD_MAX_ALLOWED_MB", host_limit)
    if category == "ASSET_PHOTO":
        policy_db.add(
            UploadPolicy(
                id=uuid4(),
                category_key=category,
                max_size_mb=5,
                allowed_extensions=[".jpg"],
                allowed_mime_types=["image/jpeg"],
                created_at=datetime(2026, 1, 1),
                updated_at=datetime(2026, 1, 1),
            )
        )
        policy_db.commit()

    with pytest.raises(HTTPException) as error:
        service.update_upload_policy(
            policy_db,
            category,
            UploadPolicyUpdate(max_size_mb=maximum, allowed_extensions=extensions),
            SimpleNamespace(id=uuid4()),
        )

    assert error.value.status_code == status
