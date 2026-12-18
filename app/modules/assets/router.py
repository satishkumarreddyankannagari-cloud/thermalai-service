import hashlib
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.core.exceptions import AppException
from app.modules.assets.photo_service import AssetPhotoService
from app.modules.assets.report_service import AssetReportService
from app.modules.assets.schemas import (
    AssetCreate,
    AssetPhotoResponse,
    AssetReportListResponse,
    AssetResponse,
    AssetStatusUpdate,
    AssetUpdate,
    BulkImportDetailsResponse,
    BulkImportFileResponse,
    BulkImportStatusResponse,
    DeleteAssetResponse,
    GeneratedCodeResponse,
    PaginatedAssetResponse,
)
from app.modules.assets.service import (
    AssetService,
    process_asset_bulk_import_background,
)
from app.modules.upload_policies.service import validate_and_scan_upload
from app.modules.users.models import User

router = APIRouter(
    prefix="/api/sites/{site_id}/assets",
    tags=["Assets"],
)


@router.post(
    "",
    response_model=AssetResponse,
    status_code=201,
)
def create_asset(
    site_id: UUID,
    payload: AssetCreate,
    request: Request,
    current_user: User = Depends(require_permission("ASSETS_CREATE")),
    db: Session = Depends(get_db),
):
    return AssetService(db).create_asset(
        site_id=site_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.get(
    "",
    response_model=PaginatedAssetResponse | list[AssetResponse],
    summary="List assets for a site with optional search, filters, and pagination",
)
def list_assets(
    site_id: UUID,
    page: int | None = Query(default=None, ge=1, description="Page number (1-based)"),
    page_size: int = Query(default=10, ge=1, le=100, description="Items per page"),
    search: str | None = Query(
        default=None, description="Search by asset name or code"
    ),
    equipment_category: str | None = Query(
        default=None, description="Filter by equipment category"
    ),
    equipment_category_id: UUID | None = Query(
        default=None, description="Filter by equipment category ID"
    ),
    asset_type_id: UUID | None = Query(
        default=None, description="Filter by asset type ID"
    ),
    asset_type: str | None = Query(
        default=None, description="Filter by asset type name"
    ),
    manufacturer_id: UUID | None = Query(
        default=None, description="Filter by manufacturer ID"
    ),
    model_id: UUID | None = Query(default=None, description="Filter by model ID"),
    criticality: str | None = Query(default=None, description="Filter by criticality"),
    is_active: bool = Query(default=True, description="Filter by active status"),
    is_deleted: bool = Query(default=False, description="Filter soft-deleted records"),
    current_user: User = Depends(require_permission("SITES_ASSETS_VIEW")),
    db: Session = Depends(get_db),
):
    clean_page = page if isinstance(page, int) else None
    clean_page_size = page_size if isinstance(page_size, int) else 10
    clean_search = search if isinstance(search, str) else None
    clean_eq_cat = equipment_category if isinstance(equipment_category, str) else None
    clean_eq_cat_id = (
        equipment_category_id if isinstance(equipment_category_id, UUID) else None
    )
    clean_at_id = asset_type_id if isinstance(asset_type_id, UUID) else None
    clean_at = asset_type if isinstance(asset_type, str) else None
    clean_mfg_id = manufacturer_id if isinstance(manufacturer_id, UUID) else None
    clean_model_id = model_id if isinstance(model_id, UUID) else None
    clean_criticality = criticality if isinstance(criticality, str) else None
    clean_is_del = is_deleted if isinstance(is_deleted, bool) else False

    return AssetService(db).list_assets(
        site_id=site_id,
        current_user=current_user,
        page=clean_page,
        page_size=clean_page_size,
        search=clean_search,
        equipment_category=clean_eq_cat,
        equipment_category_id=clean_eq_cat_id,
        asset_type_id=clean_at_id,
        asset_type=clean_at,
        manufacturer_id=clean_mfg_id,
        model_id=clean_model_id,
        criticality=clean_criticality,
        is_active=is_active,
        is_deleted=clean_is_del,
    )


def search_assets(
    site_id: UUID,
    search: str = Query(..., min_length=1),
    current_user: User = Depends(require_permission("ASSETS_SEARCH_VIEW")),
    db: Session = Depends(get_db),
):
    """
    Search assets function. Consolidated into GET /api/sites/{site_id}/assets?search=...
    Retained for backward-compatible internal Python calls.
    """
    return AssetService(db).search_assets(
        site_id=site_id,
        current_user=current_user,
        search=search,
    )


@router.get(
    "/generate-code",
    response_model=GeneratedCodeResponse,
    summary="Preview a globally unique asset code",
)
def generate_asset_code(
    site_id: UUID,
    asset_name: str = Query(..., min_length=1, max_length=150),
    current_user: User = Depends(require_permission("ASSETS_CREATE")),
    db: Session = Depends(get_db),
):
    # This endpoint returns a preview only. The POST endpoint generates and
    # reserves the final code again under the database unique constraint.
    code = AssetService(db).generate_asset_code(
        site_id=site_id,
        asset_name=asset_name,
        prefix="AST",
        current_user=current_user,
    )
    return GeneratedCodeResponse(code=code, prefix="AST")


@router.get(
    "/{asset_id}",
    response_model=AssetResponse,
)
def get_asset(
    site_id: UUID,
    asset_id: UUID,
    current_user: User = Depends(require_permission("SITES_ASSETS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetService(db).get_asset(
        site_id=site_id,
        asset_id=asset_id,
        current_user=current_user,
    )


@router.put(
    "/{asset_id}",
    response_model=AssetResponse,
    summary="Update asset details",
)
def update_asset(
    site_id: UUID,
    asset_id: UUID,
    payload: AssetUpdate,
    request: Request,
    current_user: User = Depends(require_permission("ASSETS_UPDATE")),
    db: Session = Depends(get_db),
):
    return AssetService(db).update_asset(
        site_id=site_id,
        asset_id=asset_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.patch(
    "/{asset_id}",
    response_model=AssetResponse,
    summary="Activate or deactivate an asset",
)
def update_asset_status(
    site_id: UUID,
    asset_id: UUID,
    payload: AssetStatusUpdate,
    current_user: User = Depends(require_permission("ASSETS_UPDATE")),
    db: Session = Depends(get_db),
):
    """PATCH only the asset active/inactive state.

    Request body: {"is_active": false} to deactivate,
    {"is_active": true} to activate. Soft deletion is separate.
    """
    return AssetService(db).update_asset_status(
        site_id=site_id,
        asset_id=asset_id,
        is_active=payload.is_active,
        current_user=current_user,
    )


@router.delete(
    "/{asset_id}",
    response_model=DeleteAssetResponse,
    status_code=200,
)
def delete_asset(
    site_id: UUID,
    asset_id: UUID,
    current_user: User = Depends(require_permission("ASSETS_DELETE")),
    db: Session = Depends(get_db),
):
    AssetService(db).delete_asset(
        site_id=site_id,
        asset_id=asset_id,
        current_user=current_user,
    )

    return DeleteAssetResponse(message="Asset deleted successfully")


# Asset photos


@router.post(
    "/{asset_id}/photos",
    response_model=list[AssetPhotoResponse],
    status_code=201,
)
async def upload_asset_photos(
    site_id: UUID,
    asset_id: UUID,
    files: Annotated[list[UploadFile], File()],
    current_user: Annotated[User, Depends(require_permission("ASSETS_PHOTOS_CREATE"))],
    db: Annotated[Session, Depends(get_db)],
):
    uploads = []
    for upload in files:
        try:
            await validate_and_scan_upload(db, upload, "ASSET_PHOTO")
        except ValueError as exc:
            raise AppException(str(exc), status_code=413) from exc
        uploads.append(
            (upload.filename or "photo", upload.content_type, await upload.read())
        )
    return AssetPhotoService(db).upload_photos(site_id, asset_id, uploads, current_user)


@router.get(
    "/{asset_id}/photos",
    response_model=list[AssetPhotoResponse],
)
def list_asset_photos(
    site_id: UUID,
    asset_id: UUID,
    current_user: Annotated[
        User, Depends(require_permission("ASSETS_PHOTOS_LIST_VIEW"))
    ],
    db: Annotated[Session, Depends(get_db)],
):
    return AssetPhotoService(db).list_photos(site_id, asset_id, current_user)


@router.get("/{asset_id}/photos/{photo_id}/content")
def get_asset_photo_content(
    site_id: UUID,
    asset_id: UUID,
    photo_id: UUID,
    current_user: Annotated[
        User, Depends(require_permission("ASSETS_PHOTOS_CONTENT_VIEW"))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    content, content_type, file_name = AssetPhotoService(db).get_photo_content(
        site_id, asset_id, photo_id, current_user
    )
    safe_file_name = file_name.replace('"', "").replace("\r", "").replace("\n", "")
    return Response(
        content=content,
        media_type=content_type,
        headers={
            "Content-Disposition": f'inline; filename="{safe_file_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete(
    "/{asset_id}/photos/{photo_id}",
    response_model=DeleteAssetResponse,
)
def delete_asset_photo(
    site_id: UUID,
    asset_id: UUID,
    photo_id: UUID,
    current_user: Annotated[User, Depends(require_permission("ASSETS_PHOTOS_DELETE"))],
    db: Annotated[Session, Depends(get_db)],
):
    AssetPhotoService(db).delete_photo(site_id, asset_id, photo_id, current_user)
    return DeleteAssetResponse(message="Photo deleted successfully")


@router.put(
    "/{asset_id}/photos/{photo_id}/cover",
    response_model=DeleteAssetResponse,
)
def set_asset_photo_cover(
    site_id: UUID,
    asset_id: UUID,
    photo_id: UUID,
    # Whoever can add photos can choose the cover (decided: no separate permission).
    current_user: Annotated[User, Depends(require_permission("ASSETS_PHOTOS_CREATE"))],
    db: Annotated[Session, Depends(get_db)],
):
    AssetPhotoService(db).set_cover(site_id, asset_id, photo_id, current_user)
    return DeleteAssetResponse(message="Cover photo updated")


global_router = APIRouter(
    prefix="/api/assets",
    tags=["Assets"],
)


@router.get(
    "/{asset_id}/inspection-reports",
    response_model=AssetReportListResponse,
)
def list_asset_inspection_reports(
    site_id: UUID,
    asset_id: UUID,
    current_user: Annotated[
        User, Depends(require_permission("ASSETS_INSPECTION_REPORTS_VIEW"))
    ],
    db: Annotated[Session, Depends(get_db)],
):
    return AssetReportService(db).list_reports(site_id, asset_id, current_user)


@global_router.get(
    "",
    response_model=PaginatedAssetResponse | list[AssetResponse],
)
def list_all_assets(
    page: int | None = Query(default=None, ge=1, description="Page number (1-based)"),
    page_size: int = Query(default=10, ge=1, le=100, description="Items per page"),
    search: str | None = Query(
        default=None, description="Search term for asset name or code"
    ),
    site_id: UUID | None = Query(default=None, description="Filter by site ID"),
    equipment_category: str | None = Query(
        default=None, description="Filter by equipment category"
    ),
    equipment_category_id: UUID | None = Query(
        default=None, description="Filter by equipment category ID"
    ),
    asset_type_id: UUID | None = Query(
        default=None, description="Filter by asset type ID"
    ),
    asset_type: str | None = Query(
        default=None, description="Filter by asset type name"
    ),
    manufacturer_id: UUID | None = Query(
        default=None, description="Filter by manufacturer ID"
    ),
    model_id: UUID | None = Query(default=None, description="Filter by model ID"),
    criticality: str | None = Query(default=None, description="Filter by criticality"),
    is_active: bool = Query(default=True, description="Filter by active status"),
    is_deleted: bool = Query(default=False, description="Filter soft-deleted records"),
    current_user: User = Depends(require_permission("ASSETS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    # Ensure parameter defaults when invoked directly outside FastAPI request cycle
    clean_page = page if isinstance(page, int) else None
    clean_page_size = page_size if isinstance(page_size, int) else 10
    clean_search = search if isinstance(search, str) else None
    clean_site_id = site_id if isinstance(site_id, UUID) else None
    clean_eq_cat = equipment_category if isinstance(equipment_category, str) else None
    clean_eq_cat_id = (
        equipment_category_id if isinstance(equipment_category_id, UUID) else None
    )
    clean_at_id = asset_type_id if isinstance(asset_type_id, UUID) else None
    clean_at = asset_type if isinstance(asset_type, str) else None
    clean_mfg_id = manufacturer_id if isinstance(manufacturer_id, UUID) else None
    clean_model_id = model_id if isinstance(model_id, UUID) else None
    clean_criticality = criticality if isinstance(criticality, str) else None
    clean_is_del = is_deleted if isinstance(is_deleted, bool) else False

    return AssetService(db).list_all_assets(
        current_user=current_user,
        page=clean_page,
        page_size=clean_page_size,
        search=clean_search,
        site_id=clean_site_id,
        equipment_category=clean_eq_cat,
        equipment_category_id=clean_eq_cat_id,
        asset_type_id=clean_at_id,
        asset_type=clean_at,
        manufacturer_id=clean_mfg_id,
        model_id=clean_model_id,
        criticality=clean_criticality,
        is_active=is_active,
        is_deleted=clean_is_del,
    )


def search_all_assets(
    search: Annotated[str, Query(min_length=1)],
    asset_type: Annotated[str | None, Query(min_length=1)] = None,
    site_id: UUID | None = None,
    criticality: Annotated[str | None, Query(min_length=1)] = None,
    asset_type_id: UUID | None = None,
    current_user: User = Depends(require_permission("ASSETS_SEARCH_VIEW")),
    db: Session = Depends(get_db),
):
    """
    Search all assets function. Consolidated into GET /api/assets?search=...
    Retained for backward-compatible internal Python calls.
    """
    return AssetService(db).search_all_assets(
        current_user=current_user,
        search=search,
        asset_type=asset_type,
        site_id=site_id,
        criticality=criticality,
        asset_type_id=asset_type_id,
    )


@global_router.post("/bulk-import")
async def bulk_import_assets(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    current_user: User = Depends(require_permission("ASSETS_CREATE_BULK_IMPORT")),
    db: Session = Depends(get_db),
):
    # Scan first. Exceptions stop the upload if scanning fails.
    await validate_and_scan_upload(db, file, "ASSET_IMPORT")

    file_name = file.filename or ""
    extension = file_name.lower().rsplit(".", 1)[-1] if "." in file_name else ""

    if extension not in {"csv", "xlsx"}:
        raise HTTPException(
            status_code=415,
            detail="Only CSV and XLSX files are supported.",
        )

    await file.seek(0)
    file_data = await file.read()

    if not file_data:
        raise HTTPException(
            status_code=400,
            detail="The uploaded file is empty.",
        )

    scan_sha256 = hashlib.sha256(file_data).hexdigest()

    service = AssetService(db)

    try:
        result = service.upload_bulk_import_file(
            file_name=file_name,
            file_data=file_data,
            content_type=file.content_type or "application/octet-stream",
            current_user=current_user,
            scan_sha256=scan_sha256,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    background_tasks.add_task(
        process_asset_bulk_import_background,
        result.file_id,
    )

    return result


@global_router.get(
    "/bulk-imports",
    response_model=list[BulkImportFileResponse],
)
def list_bulk_import_files(
    current_user: User = Depends(require_permission("ASSETS_BULK_IMPORT_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetService(db).list_bulk_import_files(
        current_user=current_user,
    )


@global_router.get(
    "/bulk-imports/{file_id}/assets",
    response_model=BulkImportDetailsResponse,
)
def list_bulk_import_assets(
    file_id: UUID,
    current_user: User = Depends(require_permission("ASSETS_BULK_IMPORT_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetService(db).list_bulk_import_assets(
        file_id=file_id,
        current_user=current_user,
    )


@global_router.get(
    "/{asset_id}",
    response_model=AssetResponse,
)
def get_asset_by_id(
    asset_id: UUID,
    include_deleted: bool = Query(
        default=False, description="Include inactive/soft-deleted assets"
    ),
    current_user: User = Depends(require_permission("ASSETS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetService(db).get_asset_by_id(
        asset_id=asset_id,
        current_user=current_user,
        include_deleted=include_deleted,
    )


@global_router.get(
    "/client/{client_id}",
    response_model=list[AssetResponse],
)
def get_assets_by_client(
    client_id: UUID,
    is_active: bool = Query(
        default=True, description="true = active assets, false = inactive assets"
    ),
    is_deleted: bool = Query(
        default=False, description="Include soft-deleted records when true"
    ),
    current_user: User = Depends(require_permission("ASSETS_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetService(db).list_assets_by_client(
        client_id=client_id,
        current_user=current_user,
        is_active=is_active,
        is_deleted=is_deleted,
    )


@global_router.get(
    "/bulk-import/template",
    dependencies=[Depends(require_permission("ASSETS_CREATE_BULK_IMPORT_TEMPLATE"))],
)
def download_asset_bulk_import_template():
    output = AssetService.build_bulk_import_template()

    return StreamingResponse(
        output,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": (
                'attachment; filename="assets_bulk_import_template.xlsx"'
            )
        },
    )


@global_router.get(
    "/bulk-imports/{file_id}/status",
    response_model=BulkImportStatusResponse,
)
def get_bulk_import_status(
    file_id: UUID,
    current_user: User = Depends(require_permission("ASSETS_BULK_IMPORT_STATUS")),
    db: Session = Depends(get_db),
):
    return AssetService(db).get_bulk_import_status(
        file_id=file_id,
        current_user=current_user,
    )
