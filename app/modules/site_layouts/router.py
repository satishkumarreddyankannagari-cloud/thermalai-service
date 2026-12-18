from typing import Annotated
from uuid import UUID
from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.core.exceptions import AppException
from app.modules.upload_policies.service import validate_and_scan_upload
from app.modules.site_layouts.schemas import (
    DeleteResponse,
    SiteLayoutDetailResponse,
    SiteLayoutPinCreate,
    SiteLayoutPinResponse,
    SiteLayoutPinUpdate,
    SiteLayoutResponse,
    SiteLayoutUpdate,
)
from app.modules.site_layouts.service import SiteLayoutService
from app.modules.users.models import User
router = APIRouter(prefix="/api", tags=["Site Layouts"])


@router.post(
    "/sites/{site_id}/layouts",
    response_model=SiteLayoutResponse,
    status_code=201,
)
async def create_site_layout(
    site_id: UUID,
    name: Annotated[str, Form(min_length=1, max_length=150)],
    layout_type: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    current_user: User = Depends(require_permission("SITE_LAYOUTS_CREATE")),
    db: Session = Depends(get_db),
):
    try:
        await validate_and_scan_upload(db, file, "SITE_LAYOUT")
    except ValueError as exc:
        raise AppException(str(exc), status_code=413) from exc
    content = await file.read()
    return SiteLayoutService(db).create_layout(
        site_id=site_id,
        name=name,
        layout_type=layout_type,
        file_name=file.filename or "layout-image",
        content_type=file.content_type,
        content=content,
        current_user=current_user,
    )


@router.get(
    "/sites/{site_id}/layouts",
    response_model=list[SiteLayoutResponse],
)
def list_site_layouts(
    site_id: UUID,
    current_user: User = Depends(require_permission("SITE_LAYOUTS_VIEW")),
    db: Session = Depends(get_db),
):
    return SiteLayoutService(db).list_layouts(site_id, current_user)


@router.get(
    "/sites/{site_id}/layouts/{layout_id}",
    response_model=SiteLayoutDetailResponse,
)
def get_site_layout(
    site_id: UUID,
    layout_id: UUID,
    current_user: User = Depends(require_permission("SITES_LAYOUTS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return SiteLayoutService(db).get_layout_detail(site_id, layout_id, current_user)


@router.get("/sites/{site_id}/layouts/{layout_id}/image")
def get_site_layout_image(
    site_id: UUID,
    layout_id: UUID,
    current_user: User = Depends(require_permission("SITES_LAYOUTS_IMAGE_VIEW")),
    db: Session = Depends(get_db),
):
    content, content_type, file_name = SiteLayoutService(db).get_layout_image(
        site_id, layout_id, current_user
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



@router.patch(
    "/sites/{site_id}/layouts/{layout_id}",
    response_model=SiteLayoutResponse,
)
async def update_site_layout(
    site_id: UUID,
    layout_id: UUID,
    name: Annotated[str | None, Form()] = None,
    layout_type: Annotated[str | None, Form()] = None,
    file: Annotated[UploadFile | None, File()] = None,
    current_user: User = Depends(
        require_permission("SITE_LAYOUTS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    # PATCH fields are optional individually, but an entirely empty update
    # must not be reported as successful.
    if name is None and layout_type is None and file is None:
        raise AppException(
            "At least one layout field must be supplied.",
            status_code=422,
        )

    if name is not None and not name.strip():
        raise AppException(
            "Layout name cannot be empty.",
            status_code=422,
        )

    if layout_type is not None and layout_type not in {"SITE_MAP", "SLD"}:
        raise AppException(
            "layout_type must be SITE_MAP or SLD.",
            status_code=422,
        )

    file_name: str | None = None
    content_type: str | None = None
    content: bytes | None = None

    if file is not None:
        try:
            await validate_and_scan_upload(db, file, "SITE_LAYOUT")
        except ValueError as exc:
            raise AppException(
                str(exc),
                status_code=413,
            ) from exc

        file_name = file.filename
        content_type = file.content_type
        content = await file.read()

    return SiteLayoutService(db).update_layout(
        site_id=site_id,
        layout_id=layout_id,
        name=name,
        layout_type=layout_type,
        current_user=current_user,
        file_name=file_name,
        content_type=content_type,
        content=content,
    )


@router.delete(
    "/sites/{site_id}/layouts/{layout_id}",
    response_model=DeleteResponse,
)
def delete_site_layout(
    site_id: UUID,
    layout_id: UUID,
    current_user: User = Depends(require_permission("SITE_LAYOUTS_DELETE")),
    db: Session = Depends(get_db),
):
    return SiteLayoutService(db).delete_layout(site_id, layout_id, current_user)


@router.post(
    "/sites/{site_id}/layouts/{layout_id}/pins",
    response_model=SiteLayoutPinResponse,
    status_code=201,
)
def create_asset_pin(
    site_id: UUID,
    layout_id: UUID,
    payload: SiteLayoutPinCreate,
    current_user: User = Depends(require_permission("SITES_LAYOUTS_PINS_CREATE")),
    db: Session = Depends(get_db),
):
    return SiteLayoutService(db).create_pin(
        site_id, layout_id, payload.model_dump(), current_user
    )


@router.patch(
    "/sites/{site_id}/layouts/{layout_id}/pins/{pin_id}",
    response_model=SiteLayoutPinResponse,
)
def update_asset_pin(
    site_id: UUID,
    layout_id: UUID,
    pin_id: UUID,
    payload: SiteLayoutPinUpdate,
    current_user: User = Depends(require_permission("SITES_LAYOUTS_PINS_PATCH")),
    db: Session = Depends(get_db),
):
    return SiteLayoutService(db).update_pin(
        site_id, layout_id, pin_id,
        payload.model_dump(exclude_unset=True), current_user,
    )


@router.delete(
    "/sites/{site_id}/layouts/{layout_id}/pins/{pin_id}",
    response_model=DeleteResponse,
)
def delete_asset_pin(
    site_id: UUID,
    layout_id: UUID,
    pin_id: UUID,
    current_user: User = Depends(require_permission("SITES_LAYOUTS_PINS_DELETE")),
    db: Session = Depends(get_db),
):
    return SiteLayoutService(db).delete_pin(site_id, layout_id, pin_id, current_user)
