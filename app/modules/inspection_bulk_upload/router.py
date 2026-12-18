from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.inspection_bulk_upload.schemas import (
    BulkUploadConfirmationResponse,
    BulkUploadFileResponse,
    BulkUploadHistoryDetailResponse,
    BulkUploadHistoryListResponse,
    BulkUploadHistoryStatus,
    BulkUploadImageClassificationRequest,
    BulkUploadImageFileResponse,
    BulkUploadImageInspectionTagRequest,
    BulkUploadImageRemovalResponse,
    BulkUploadImagesBulkTagRequest,
    BulkUploadPairMutationResponse,
    BulkUploadReviewValidationResponse,
    BulkUploadSessionDetailResponse,
    BulkUploadSessionResponse,
    ManualImagePairRequest,
    PairingPreviewResponse,
)
from app.modules.inspection_bulk_upload.service import (
    BulkUploadService,
)
from app.modules.upload_policies.service import validate_and_scan_upload
from app.modules.users.models import User

router = APIRouter(
    prefix="/api/inspections",
    tags=["Inspection Bulk Upload"],
)


@router.post(
    "/tickets/{ticket_id}/bulk-upload-sessions",
    response_model=BulkUploadSessionResponse,
    status_code=201,
    summary="Create a ticket-level bulk image upload session",
)
def create_bulk_upload_session(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_TICKETS_BULK_UPLOAD_SESSIONS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).create_bulk_upload_session(
        ticket_id=ticket_id,
        current_user=current_user,
    )


@router.get(
    "/tickets/{ticket_id}/bulk-upload-sessions/current",
    response_model=BulkUploadSessionDetailResponse | None,
    summary="Get the current bulk upload session for a ticket",
)
def get_current_bulk_upload_session(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_TICKETS_BULK_UPLOAD_SESSIONS_CURRENT_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).get_current_bulk_upload_session_detail(
        ticket_id=ticket_id,
        current_user=current_user,
    )


@router.get(
    "/tickets/{ticket_id}/bulk-upload-sessions",
    response_model=BulkUploadHistoryListResponse,
    summary="List visible bulk upload sessions for a ticket",
)
def list_bulk_upload_history(
    ticket_id: UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    status: BulkUploadHistoryStatus | None = Query(default=None),
    current_user: User = Depends(
        require_permission("INSPECTIONS_TICKETS_BULK_UPLOAD_SESSIONS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).list_bulk_upload_history(
        ticket_id=ticket_id,
        current_user=current_user,
        page=page,
        page_size=page_size,
        status=status,
    )


@router.get(
    "/tickets/{ticket_id}/bulk-upload-sessions/{session_id}/history",
    response_model=BulkUploadHistoryDetailResponse,
    summary="Get read-only bulk upload session history",
)
def get_bulk_upload_history_detail(
    ticket_id: UUID,
    session_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_TICKETS_BULK_UPLOAD_SESSIONS_HISTORY_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).get_bulk_upload_history_detail(
        ticket_id=ticket_id,
        session_id=session_id,
        current_user=current_user,
    )


@router.post(
    "/bulk-upload-sessions/{session_id}/files",
    response_model=BulkUploadFileResponse,
    status_code=201,
    summary="Upload an individual image into a bulk upload session",
)
async def upload_bulk_upload_file(
    session_id: UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_FILES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    policy = await validate_and_scan_upload(db, file, "INSPECTION_BULK_IMAGE")

    # 2. Reset file pointer after scanning
    await file.seek(0)

    # 3. Read uploaded content
    max_bytes = policy.max_size_mb * 1024 * 1024
    file_bytes = await file.read(max_bytes + 1)

    if len(file_bytes) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds the configured {policy.max_size_mb} MB limit.",
        )

    if not file_bytes:
        raise HTTPException(
            status_code=400,
            detail="Uploaded image is empty.",
        )

    # 4. Delegate storage and metadata handling to BulkUploadService
    return BulkUploadService(db).upload_bulk_upload_file(
        session_id=session_id,
        file_name=file.filename or "",
        file_bytes=file_bytes,
        current_user=current_user,
    )


@router.get(
    "/bulk-upload-sessions/{session_id}",
    response_model=BulkUploadSessionDetailResponse,
    summary="Get bulk upload session and uploaded image details",
)
def get_bulk_upload_session(
    session_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_DETAILS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).get_bulk_upload_session_detail(
        session_id=session_id,
        current_user=current_user,
    )


@router.post(
    "/bulk-upload-sessions/{session_id}/reopen-upload",
    response_model=BulkUploadSessionResponse,
    summary="Return a review session to uploading so more images can be added",
)
def reopen_bulk_upload_for_more_files(
    session_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_FILES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).reopen_bulk_upload_for_more_files(
        session_id=session_id,
        current_user=current_user,
    )


@router.post(
    "/bulk-upload-sessions/{session_id}/pairing-preview",
    response_model=PairingPreviewResponse,
    summary="Generate automatic thermal and optical pairing preview",
)
def generate_bulk_upload_pairing_preview(
    session_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_PAIRING_PREVIEW_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).generate_bulk_upload_pairing_preview(
        session_id=session_id,
        current_user=current_user,
    )


@router.patch(
    "/bulk-upload-sessions/{session_id}/images/{image_id}/classification",
    response_model=BulkUploadImageFileResponse,
    summary="Correct image modality classification",
)
def update_bulk_upload_image_classification(
    session_id: UUID,
    image_id: UUID,
    request: BulkUploadImageClassificationRequest,
    current_user: User = Depends(
        require_permission(
            "INSPECTIONS_BULK_UPLOAD_SESSIONS_IMAGES_CLASSIFICATION_PATCH"
        )
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).update_bulk_upload_image_classification(
        session_id=session_id,
        image_id=image_id,
        image_type=request.image_type,
        current_user=current_user,
    )


@router.post(
    "/bulk-upload-sessions/{session_id}/pairings",
    response_model=BulkUploadPairMutationResponse,
    summary="Manually pair a FLIR thermal image with an optical image",
)
def create_manual_image_pair(
    session_id: UUID,
    request: ManualImagePairRequest,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_PAIRINGS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).create_manual_image_pair(
        session_id=session_id,
        thermal_image_id=request.thermal_image_id,
        optical_image_id=request.optical_image_id,
        current_user=current_user,
    )


@router.post(
    "/bulk-upload-sessions/{session_id}/images/{image_id}/standalone",
    response_model=BulkUploadImageFileResponse,
    summary="Mark an image as standalone single modality",
)
def mark_bulk_upload_image_standalone(
    session_id: UUID,
    image_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_IMAGES_STANDALONE_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).mark_bulk_upload_image_standalone(
        session_id=session_id,
        image_id=image_id,
        current_user=current_user,
    )


@router.patch(
    "/bulk-upload-sessions/{session_id}/images/bulk-tag",
    response_model=list[BulkUploadImageFileResponse],
    summary="Allocate multiple images to an inspection",
)
def bulk_tag_upload_images(
    session_id: UUID,
    request: BulkUploadImagesBulkTagRequest,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_IMAGES_BULK_TAG_PATCH")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).bulk_tag_upload_images(
        session_id=session_id,
        image_ids=request.image_ids,
        inspection_id=request.inspection_id,
        current_user=current_user,
    )


@router.patch(
    "/bulk-upload-sessions/{session_id}/images/{image_id}/inspection",
    response_model=BulkUploadImageFileResponse,
    summary="Allocate an individual image to an inspection",
)
def tag_bulk_upload_image(
    session_id: UUID,
    image_id: UUID,
    request: BulkUploadImageInspectionTagRequest,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_IMAGES_INSPECTION_PATCH")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).tag_bulk_upload_image(
        session_id=session_id,
        image_id=image_id,
        inspection_id=request.inspection_id,
        current_user=current_user,
    )


@router.get(
    "/bulk-upload-sessions/{session_id}/validation",
    response_model=BulkUploadReviewValidationResponse,
    summary="Validate all images and allocations in a bulk upload session",
)
def validate_bulk_upload_session(
    session_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_VALIDATION_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).validate_bulk_upload_session(
        session_id=session_id,
        current_user=current_user,
    )


@router.post(
    "/bulk-upload-sessions/{session_id}/confirm",
    response_model=BulkUploadConfirmationResponse,
    summary="Confirm session and transfer ownership to inspections",
)
def confirm_bulk_upload_session(
    session_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_CONFIRM_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).confirm_bulk_upload_session(
        session_id=session_id,
        current_user=current_user,
    )


@router.delete(
    "/bulk-upload-sessions/{session_id}/images/{image_id}",
    response_model=BulkUploadImageRemovalResponse,
    summary="Remove an uploaded image from active session",
)
def remove_bulk_upload_image(
    session_id: UUID,
    image_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_IMAGES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).remove_bulk_upload_image(
        session_id=session_id,
        image_id=image_id,
        current_user=current_user,
    )


@router.get(
    "/bulk-upload-sessions/{session_id}/images/{image_id}/content",
    summary="Stream bulk upload image content from storage for preview",
    response_class=StreamingResponse,
)
def get_bulk_upload_image_content(
    session_id: UUID,
    image_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_IMAGES_CONTENT_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).stream_bulk_upload_image(
        session_id=session_id,
        image_id=image_id,
        current_user=current_user,
    )


@router.post(
    "/bulk-upload-sessions/{session_id}/cancel",
    response_model=BulkUploadSessionResponse,
    summary="Cancel an active bulk upload session",
)
def cancel_bulk_upload_session(
    session_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_BULK_UPLOAD_SESSIONS_CANCEL_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return BulkUploadService(db).cancel_bulk_upload_session(
        session_id=session_id,
        current_user=current_user,
    )
