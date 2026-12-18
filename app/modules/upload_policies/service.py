import io
import logging
import zipfile
from pathlib import Path

from fastapi import HTTPException, UploadFile
from sqlalchemy.orm import Session
from starlette.datastructures import Headers

from app.common.utils import utc_now
from app.core.config import settings
from app.modules.upload_policies.models import UploadPolicy
from app.modules.upload_policies.schemas import UploadPolicyResponse, UploadPolicyUpdate
from app.modules.users.models import User

logger = logging.getLogger(__name__)

EXTENSION_MIME_TYPES = {
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".csv": "text/csv",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".gif": "image/gif",
    ".ico": "image/vnd.microsoft.icon",
    ".jfif": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".txt": "text/plain",
    ".webp": "image/webp",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

CATEGORY_SUPPORTED_EXTENSIONS = {
    "ASSET_IMPORT": {".csv", ".xlsx"},
    "ASSET_PHOTO": {".jpg", ".jpeg", ".png", ".webp"},
    "CERTIFICATE": {".pdf", ".jpg", ".jpeg", ".png"},
    "CONTRACT_DOCUMENT": {
        ".pdf", ".doc", ".docx", ".png", ".jpg", ".jpeg", ".txt"
    },
    "FINDING_PHOTO": {
        ".jpg", ".jpeg", ".png", ".webp", ".gif", ".tif", ".tiff"
    },
    "INSPECTION_BULK_IMAGE": {".jpg", ".jpeg", ".png"},
    "INSPECTION_IMAGE": {
        ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"
    },
    "REPORT_LOGO": {
        ".png", ".jpg", ".jpeg", ".jfif", ".svg", ".webp", ".gif", ".avif",
        ".bmp", ".tif", ".tiff", ".ico",
    },
    "SIGNATURE_IMAGE": {".jpg", ".jpeg", ".png"},
    "SITE_LAYOUT": {".jpg", ".jpeg", ".png", ".webp"},
    "TICKET_ATTACHMENT": {
        ".pdf", ".xlsx", ".xls", ".csv", ".png", ".jpg", ".jpeg",
        ".gif", ".webp", ".txt", ".doc", ".docx",
    },
}

CATEGORY_LABELS = {
    "ASSET_IMPORT": "Asset imports",
    "ASSET_PHOTO": "Asset photos",
    "CERTIFICATE": "Professional certificates",
    "CONTRACT_DOCUMENT": "Contract and SLA documents",
    "FINDING_PHOTO": "Inspection finding photos",
    "INSPECTION_BULK_IMAGE": "Bulk inspection images",
    "INSPECTION_IMAGE": "Inspection images",
    "REPORT_LOGO": "Report template logos",
    "SIGNATURE_IMAGE": "Signature images",
    "SITE_LAYOUT": "Site layout images",
    "TICKET_ATTACHMENT": "Ticket attachments",
}

DEFAULT_POLICIES = {
    "ASSET_IMPORT": (25, [".csv", ".xlsx"]),
    # Sizes above settings.UPLOAD_MAX_ALLOWED_MB are capped when seeded.
    "ASSET_PHOTO": (10, [".jpg", ".jpeg", ".png", ".webp"]),
    "CERTIFICATE": (25, [".pdf", ".jpg", ".jpeg", ".png"]),
    "CONTRACT_DOCUMENT": (
        25, [".pdf", ".doc", ".docx", ".png", ".jpg", ".jpeg", ".txt"]
    ),
    "FINDING_PHOTO": (
        25, [".jpg", ".jpeg", ".png", ".webp", ".gif", ".tif", ".tiff"]
    ),
    "INSPECTION_BULK_IMAGE": (5, [".jpg", ".jpeg", ".png"]),
    "INSPECTION_IMAGE": (
        25, [".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"]
    ),
    "REPORT_LOGO": (
        25, [".png", ".jpg", ".jpeg", ".jfif", ".svg", ".webp", ".gif", ".avif",
             ".bmp", ".tif", ".tiff", ".ico"]
    ),
    "SIGNATURE_IMAGE": (1, [".jpg", ".jpeg", ".png"]),
    "SITE_LAYOUT": (25, [".jpg", ".jpeg", ".png", ".webp"]),
    "TICKET_ATTACHMENT": (
        25, [".pdf", ".xlsx", ".xls", ".csv", ".png", ".jpg", ".jpeg",
             ".gif", ".webp", ".txt", ".doc", ".docx"]
    ),
}

MIME_ALIASES = {
    "application/octet-stream": None,
    "application/zip": None,
    "image/jpg": "image/jpeg",
    "image/jfif": "image/jpeg",
    "image/x-png": "image/png",
    "image/vnd.microsoft.icon": "image/vnd.microsoft.icon",
}


def _policy_response(policy: UploadPolicy) -> UploadPolicyResponse:
    return UploadPolicyResponse(
        id=str(policy.id),
        category_key=policy.category_key,
        label=CATEGORY_LABELS.get(policy.category_key, policy.category_key),
        max_size_mb=policy.max_size_mb,
        allowed_extensions=policy.allowed_extensions,
        allowed_mime_types=policy.allowed_mime_types,
        supported_extensions=sorted(
            CATEGORY_SUPPORTED_EXTENSIONS.get(policy.category_key, set())
        ),
        max_allowed_size_mb=settings.UPLOAD_MAX_ALLOWED_MB,
        updated_at=policy.updated_at,
    )


def seed_default_upload_policies(db: Session) -> None:
    """Insert defaults only for new categories; preserve Admin-edited policies.

    Any stored size above settings.UPLOAD_MAX_ALLOWED_MB is lowered to it,
    because uploads larger than the hosting limit can never succeed.
    """
    size_cap = settings.UPLOAD_MAX_ALLOWED_MB
    now = utc_now()
    changed = False

    existing_policies = db.query(UploadPolicy).all()
    for policy in existing_policies:
        if policy.max_size_mb > size_cap:
            logger.info(
                "Lowering %s upload limit from %s MB to the %s MB maximum.",
                policy.category_key,
                policy.max_size_mb,
                size_cap,
            )
            policy.max_size_mb = size_cap
            policy.updated_at = now
            changed = True

    existing = {policy.category_key for policy in existing_policies}
    for category_key, (max_size_mb, extensions) in DEFAULT_POLICIES.items():
        if category_key in existing:
            continue
        db.add(
            UploadPolicy(
                category_key=category_key,
                max_size_mb=min(max_size_mb, size_cap),
                allowed_extensions=extensions,
                allowed_mime_types=sorted(
                    {EXTENSION_MIME_TYPES[extension] for extension in extensions}
                ),
                created_at=now,
                updated_at=now,
            )
        )
        changed = True
    if changed:
        db.commit()


def list_upload_policies(db: Session) -> list[UploadPolicyResponse]:
    records = (
        db.query(UploadPolicy)
        .order_by(UploadPolicy.category_key.asc())
        .all()
    )
    return [_policy_response(record) for record in records]


def update_upload_policy(
    db: Session,
    category_key: str,
    data: UploadPolicyUpdate,
    current_user: User,
) -> UploadPolicyResponse:
    policy = (
        db.query(UploadPolicy)
        .filter(UploadPolicy.category_key == category_key)
        .with_for_update()
        .first()
    )
    if policy is None:
        raise HTTPException(status_code=404, detail="Upload policy not found.")

    if data.max_size_mb > settings.UPLOAD_MAX_ALLOWED_MB:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Maximum allowed size is {settings.UPLOAD_MAX_ALLOWED_MB} MB."
            ),
        )

    supported_extensions = CATEGORY_SUPPORTED_EXTENSIONS[category_key]
    unsupported = sorted(set(data.allowed_extensions) - supported_extensions)
    if unsupported:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Unsupported file types for {CATEGORY_LABELS[category_key]}: "
                + ", ".join(unsupported)
            ),
        )

    policy.max_size_mb = data.max_size_mb
    policy.allowed_extensions = data.allowed_extensions
    policy.allowed_mime_types = sorted(
        {EXTENSION_MIME_TYPES[extension] for extension in data.allowed_extensions}
    )
    policy.updated_by = current_user.id
    policy.updated_at = utc_now()
    db.commit()
    db.refresh(policy)
    return _policy_response(policy)


def get_upload_policy(db: Session, category_key: str) -> UploadPolicy:
    policy = (
        db.query(UploadPolicy)
        .filter(UploadPolicy.category_key == category_key)
        .first()
    )
    if policy is None:
        logger.error("Missing upload policy category=%s", category_key)
        raise HTTPException(
            status_code=503,
            detail="Upload policy is not initialized. Contact an administrator.",
        )
    return policy


def _validate_signature(extension: str, prefix: bytes, file_obj) -> None:
    valid = True
    if extension in {".jpg", ".jpeg", ".jfif"}:
        valid = prefix.startswith(b"\xff\xd8\xff")
    elif extension == ".png":
        valid = prefix.startswith(b"\x89PNG\r\n\x1a\n")
    elif extension == ".gif":
        valid = prefix.startswith((b"GIF87a", b"GIF89a"))
    elif extension == ".webp":
        valid = len(prefix) >= 12 and prefix[:4] == b"RIFF" and prefix[8:12] == b"WEBP"
    elif extension in {".tif", ".tiff"}:
        valid = prefix.startswith((b"II*\x00", b"MM\x00*"))
    elif extension == ".bmp":
        valid = prefix.startswith(b"BM")
    elif extension == ".ico":
        valid = prefix.startswith(b"\x00\x00\x01\x00")
    elif extension == ".avif":
        valid = len(prefix) >= 12 and prefix[4:12] in (b"ftypavif", b"ftypavis")
    elif extension == ".pdf":
        valid = prefix.startswith(b"%PDF-")
    elif extension in {".doc", ".xls"}:
        valid = prefix.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        if extension == ".xls" and prefix.startswith(b"PK"):
            valid = _zip_contains(file_obj, "xl/workbook.xml")
    elif extension in {".docx", ".xlsx"}:
        required_member = "word/document.xml" if extension == ".docx" else "xl/workbook.xml"
        valid = prefix.startswith(b"PK") and _zip_contains(file_obj, required_member)
    elif extension == ".svg":
        sample = prefix.lstrip()
        valid = (
            sample.startswith(b"<svg")
            or (sample.startswith(b"<?xml") and b"<svg" in sample)
        )
    elif extension in {".csv", ".txt"}:
        valid = b"\x00" not in prefix

    if not valid:
        raise HTTPException(
            status_code=415,
            detail="The file content does not match its filename extension.",
        )


def _zip_contains(file_obj, required_member: str) -> bool:
    try:
        file_obj.seek(0)
        with zipfile.ZipFile(file_obj) as archive:
            return required_member in archive.namelist()
    except (OSError, zipfile.BadZipFile):
        return False
    finally:
        file_obj.seek(0)


def validate_upload(
    db: Session,
    file: UploadFile,
    category_key: str,
) -> UploadPolicy:
    policy = get_upload_policy(db, category_key)
    # Defensive: never exceed the hosting maximum even if a stored value does.
    max_size_mb = min(policy.max_size_mb, settings.UPLOAD_MAX_ALLOWED_MB)
    max_size_bytes = max_size_mb * 1024 * 1024
    declared_size = file.size
    if declared_size is not None and declared_size > max_size_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds the configured {max_size_mb} MB limit.",
        )

    file_name = Path((file.filename or "").replace("\\", "/")).name
    extension = Path(file_name).suffix.lower()
    if extension not in policy.allowed_extensions:
        raise HTTPException(
            status_code=415,
            detail=(
                "Unsupported file type. Allowed types: "
                + ", ".join(policy.allowed_extensions)
            ),
        )

    expected_mime = EXTENSION_MIME_TYPES[extension]
    declared_mime = (file.content_type or "").lower().strip()
    normalized_mime = MIME_ALIASES.get(declared_mime, declared_mime)
    if normalized_mime and normalized_mime != expected_mime:
        raise HTTPException(
            status_code=415,
            detail="The declared file type does not match its filename extension.",
        )

    file.file.seek(0)
    prefix = file.file.read(8192)
    file.file.seek(0)
    if not prefix:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    _validate_signature(extension, prefix, file.file)
    return policy


async def validate_and_scan_upload(
    db: Session,
    file: UploadFile,
    category_key: str,
) -> UploadPolicy:
    policy = validate_upload(db, file, category_key)
    from app.common.malware.malware_scanner import scanner

    await scanner.scan_upload_file(
        file,
        max_size_bytes=min(policy.max_size_mb, settings.UPLOAD_MAX_ALLOWED_MB)
        * 1024
        * 1024,
        fail_closed=True,
    )
    return policy


def validate_upload_bytes(
    db: Session,
    *,
    file_name: str,
    content_type: str | None,
    content: bytes,
    category_key: str,
) -> UploadPolicy:
    return validate_upload(
        db,
        UploadFile(
            filename=file_name,
            file=io.BytesIO(content),
            size=len(content),
            headers=Headers(
                {"content-type": content_type or "application/octet-stream"}
            ),
        ),
        category_key,
    )
