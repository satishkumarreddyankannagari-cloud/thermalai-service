
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.report_configuration.schemas import (
    ReportTemplateCreate,
    ReportTemplateResponse,
    ReportTemplateUpdate,
)
from app.modules.report_configuration.service import ReportTemplateService
from app.modules.upload_policies.service import (
    EXTENSION_MIME_TYPES,
    validate_and_scan_upload,
)
from app.modules.users.models import User


router = APIRouter(
    prefix="/api/report-configuration",
    tags=["Report Configuration"],
)


def _resp(svc: ReportTemplateService, template) -> ReportTemplateResponse:
    """Enrich a ReportTemplate ORM object with computed client_name."""
    return ReportTemplateResponse(**svc._enrich(template))


# =========================================================
# POST /api/report-configuration/upload-logo
# Uploads a logo image to MinIO and returns the public URL.
# =========================================================

@router.get(
    "/logo",
    summary="Proxy a stored logo image from MinIO (no auth required — logos are public branding assets)",
    responses={200: {"content": {"image/*": {}}}},
)
def proxy_logo(
    url: str = Query(..., description="The full MinIO URL of the logo to proxy"),
):
    import io
    import logging as _logging
    from urllib.parse import urlparse, unquote
    from fastapi import HTTPException as _HTTPException
    from app.core.minio_client import minio_client, MINIO_BUCKET

    _log = _logging.getLogger(__name__)

    # ── Extract object name from the stored URL ───────────────────────────────
    # The stored URL is built by FileMetadataService.build_storage_url():
    #   https://<endpoint>/<bucket>/<object_path>
    # We only need the object_path — everything after /<bucket>/
    # Use urlparse so http:// and https:// both work.
    try:
        parsed   = urlparse(unquote(url))
        url_path = parsed.path  # e.g. /thermalai/report_templates/logos/uuid.png
    except Exception:
        raise _HTTPException(status_code=400, detail="Invalid logo URL.")

    bucket_prefix = f"/{MINIO_BUCKET}/"
    if not url_path.startswith(bucket_prefix):
        # Try stripping just a leading slash + any bucket-like prefix
        # Fallback: try treating the whole path (minus leading slash) as object
        _log.warning(
            "proxy_logo: unexpected path=%r, bucket_prefix=%r — attempting fallback",
            url_path, bucket_prefix,
        )
        # Last resort: find the bucket name anywhere in the path
        marker = f"/{MINIO_BUCKET}/"
        idx = url_path.find(marker)
        if idx == -1:
            raise _HTTPException(status_code=400, detail="Logo URL bucket not allowed.")
        url_path = url_path[idx:]  # re-anchor from the bucket prefix

    object_name = url_path[len(bucket_prefix):]
    if not object_name:
        raise _HTTPException(status_code=400, detail="Empty object path.")

    return _stream_logo_object(object_name)


@router.get(
    "/logo-by-path",
    summary="Proxy a logo directly by MinIO object path (no URL parsing needed)",
    responses={200: {"content": {"image/*": {}}}},
)
def proxy_logo_by_path(
    path: str = Query(..., description="MinIO object path, e.g. report_templates/logos/uuid.png"),
):
    """Simpler proxy: takes the object path directly, skips all URL parsing."""
    from fastapi import HTTPException as _HTTPException
    if not path or path.startswith("/") or ".." in path:
        raise _HTTPException(status_code=400, detail="Invalid object path.")
    return _stream_logo_object(path)


def _stream_logo_object(object_name: str):
    """Shared logic: fetch object_name from MinIO and stream as image."""
    import io
    import logging as _logging
    from fastapi import HTTPException as _HTTPException
    from app.core.minio_client import minio_client, MINIO_BUCKET

    _log = _logging.getLogger(__name__)

    ext = object_name.rsplit(".", 1)[-1].lower() if "." in object_name else ""
    _CT_MAP = {
        "png":   "image/png",
        "jpg":   "image/jpeg",
        "jpeg":  "image/jpeg",
        "jfif":  "image/jpeg",
        "pjpeg": "image/jpeg",
        "pjp":   "image/jpeg",
        "svg":   "image/svg+xml",
        "webp":  "image/webp",
        "gif":   "image/gif",
        "avif":  "image/avif",
        "bmp":   "image/bmp",
        "tiff":  "image/tiff",
        "tif":   "image/tiff",
        "ico":   "image/x-icon",
    }
    if ext not in _CT_MAP:
        raise _HTTPException(
            status_code=400,
            detail=f"File type '.{ext}' is not an allowed image type.",
        )

    try:
        stat = minio_client.stat_object(MINIO_BUCKET, object_name)
        content_type = stat.content_type or _CT_MAP[ext]
    except Exception:
        content_type = _CT_MAP[ext]

    try:
        response = minio_client.get_object(MINIO_BUCKET, object_name)
        try:
            data = response.read()
        finally:
            response.close()
            response.release_conn()
    except Exception as exc:
        _log.error(
            "proxy_logo: failed to fetch object=%r bucket=%r error=%s",
            object_name, MINIO_BUCKET, exc,
        )
        raise _HTTPException(
            status_code=502,
            detail=f"Could not fetch logo from storage: {exc}",
        ) from exc

    return StreamingResponse(
        io.BytesIO(data),
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.post(
    "/upload-logo",
    summary="Upload a logo image for a report template",
)
async def upload_logo(
    file: UploadFile = File(..., description="Logo image (PNG, JPG, SVG, WebP)"),
    current_user: User = Depends(
        require_permission("REPORT_CONFIGURATION_UPLOAD_LOGO_CREATE")
    ),
    db: Session = Depends(get_db),
):
    import io
    import logging
    from fastapi import HTTPException
    from app.common.file_constants import FileParentType
    from app.common.utils import generate_uuid
    from app.core.minio_client import upload_file as minio_upload
    from app.modules.files.file_metadata_service import FileMetadataService

    _log = logging.getLogger(__name__)

    await validate_and_scan_upload(db, file, "REPORT_LOGO")

    # ── Read file bytes after scan (scan resets cursor to 0) ─────────────────
    file_bytes = await file.read()
    file_size  = len(file_bytes)
    if file_size == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    ext         = (file.filename or "logo").rsplit(".", 1)[-1].lower()
    ct          = EXTENSION_MIME_TYPES[f".{ext}"]
    object_name = f"report_templates/logos/{generate_uuid()}.{ext}"

    minio_upload(
        file_object=io.BytesIO(file_bytes),
        object_name=object_name,
        content_type=ct,
        file_size=file_size,
    )

    logo_url = FileMetadataService.build_storage_url(object_name)

    # ── Record file metadata in DB ────────────────────────────────────────────
    try:
        FileMetadataService.record_upload(
            db,
            parent_type=FileParentType.REPORT_TEMPLATE,
            parent_id=None,
            purpose="report_template_logo",
            file_name=file.filename or f"logo.{ext}",
            mime_type=ct,
            file_size=file_size,
            storage_path=object_name,
            uploaded_by=current_user.id,
            scan_status="CLEAN",
        )
        db.commit()
    except Exception:
        _log.exception(
            "upload_logo: failed to record file metadata — upload succeeded, "
            "metadata not saved. object=%s",
            object_name,
        )
        # Non-fatal: the file is already in MinIO

    return {"logo_url": logo_url}


@router.get(
    "/effective",
    response_model=ReportTemplateResponse,
)
def get_effective_template(
    customer_id: UUID | None = Query(default=None),
    current_user: User = Depends(
        require_permission("REPORT_CONFIGURATION_EFFECTIVE_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    svc = ReportTemplateService(db)
    return _resp(svc, svc.get_effective_template(customer_id=customer_id))


@router.post(
    "",
    response_model=ReportTemplateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_template(
    payload: ReportTemplateCreate,
    current_user: User = Depends(
        require_permission("REPORT_CONFIGURATION_CREATE")
    ),
    db: Session = Depends(get_db),
):
    svc = ReportTemplateService(db)
    return _resp(svc, svc.create_template(data=payload, current_user=current_user))


@router.get(
    "",
    response_model=list[ReportTemplateResponse],
)
def list_templates(
    customer_id: UUID | None = Query(default=None),
    include_global: bool = Query(default=True),
    active_only: bool = Query(default=False),
    current_user: User = Depends(
        require_permission("REPORT_CONFIGURATION_VIEW")
    ),
    db: Session = Depends(get_db),
):
    svc = ReportTemplateService(db)
    return [_resp(svc, t) for t in svc.list_templates(
        customer_id=customer_id,
        include_global=include_global,
        active_only=active_only,
    )]


@router.get(
    "/{template_id}",
    response_model=ReportTemplateResponse,
)
def get_template(
    template_id: UUID,
    current_user: User = Depends(
        require_permission("REPORT_CONFIGURATION_DETAILS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    svc = ReportTemplateService(db)
    return _resp(svc, svc.get_template(template_id))


@router.put(
    "/{template_id}",
    response_model=ReportTemplateResponse,
)
def update_template(
    template_id: UUID,
    payload: ReportTemplateUpdate,
    current_user: User = Depends(
        require_permission("REPORT_CONFIGURATION_UPDATE_2")
    ),
    db: Session = Depends(get_db),
):
    svc = ReportTemplateService(db)
    return _resp(svc, svc.update_template(
        template_id=template_id,
        data=payload,
        current_user=current_user,
    ))


@router.delete(
    "/{template_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete a report template",
)
def delete_template(
    template_id: UUID,
    current_user: User = Depends(
        require_permission("REPORT_CONFIGURATION_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    ReportTemplateService(db).delete_template(
        template_id=template_id,
        current_user=current_user,
    )


@router.get(
    "/{template_id}/download",
    summary="Download a report template as a sample PDF",
    responses={200: {"content": {"application/pdf": {}}}},
)
def download_template_pdf(
    template_id: UUID,
    current_user: User = Depends(
        require_permission("REPORT_CONFIGURATION_DOWNLOAD_VIEW")
    ),
    db: Session = Depends(get_db),
):
    """
    Generates a sample PDF using the chosen template's branding settings
    (logo, colours, header, footer, font sizes, disclaimer) and returns
    it as a downloadable file — without needing a real inspection.
    """
    pdf_bytes = ReportTemplateService(db).generate_sample_pdf(template_id)
    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="template-sample-{template_id}.pdf"',
            "Content-Length": str(len(pdf_bytes)),
        },
    )
