
from uuid import UUID

from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_permission
from app.core.exceptions import AppException

from app.modules.competencies.schemas import (
    AdminProfessionalProfileResponse,
    ProfessionalProfileReviewRequest,
    ProfessionalProfileReviewResponse,
    ProfessionalProfileCreate,
    ProfessionalProfileUpdate,
    ProfessionalProfileResponse,
    ProfessionalProfileSubmitResponse,
    ProfessionalProfileDeleteResponse,
    CertificateUploadResponse,
)
from app.modules.competencies.service import CompetencyService
from app.modules.users.models import User
from app.modules.upload_policies.service import validate_and_scan_upload


router = APIRouter(
    prefix="/api/users/profile",
    tags=["Site Engineer Professional Profile"],
)


def get_competency_service(
    db: Session = Depends(get_db),
) -> CompetencyService:
    return CompetencyService(db)


# =========================================================
# PROFESSIONAL PROFILE
# =========================================================

@router.get(
    "/professional",
    response_model=ProfessionalProfileResponse | None,
)
def get_my_professional_profile(
    current_user: User = Depends(get_current_user),
    service: CompetencyService = Depends(get_competency_service),
):
    return service.get_profile(
        current_user=current_user,
    )


@router.post(
    "/professional",
    response_model=ProfessionalProfileResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_my_professional_profile(
    payload: ProfessionalProfileCreate,
    current_user: User = Depends(get_current_user),
    service: CompetencyService = Depends(get_competency_service),
):
    return service.create_profile(
        data=payload,
        current_user=current_user,
    )


@router.put(
    "/professional/{profile_id}",
    response_model=ProfessionalProfileResponse,
)
def update_my_professional_profile(
    profile_id: UUID,
    payload: ProfessionalProfileUpdate,
    current_user: User = Depends(get_current_user),
    service: CompetencyService = Depends(get_competency_service),
):
    return service.update_profile(
        profile_id=profile_id,
        data=payload,
        current_user=current_user,
    )


# =========================================================
# CERTIFICATE UPLOAD
# =========================================================

@router.post(
    "/professional/{profile_id}/certificate",
    response_model=CertificateUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_my_certificate(
    profile_id: UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    service: CompetencyService = Depends(get_competency_service),
):
    try:
        await validate_and_scan_upload(service.db, file, "CERTIFICATE")

    except ValueError as exc:
        raise AppException(
            str(exc),
            status_code=413,
        ) from exc

    content = await file.read()

    # Run in a worker thread: a slow or stuck file storage must not block
    # every other request.
    return await run_in_threadpool(
        service.upload_certificate,
        profile_id=profile_id,
        file_name=file.filename or "certificate",
        content_type=file.content_type,
        content=content,
        current_user=current_user,
    )


# Multiple certificates: upload the file of one certificate.
@router.post(
    "/professional/{profile_id}/certificates/{certificate_id}/file",
    response_model=CertificateUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_my_certificate_file(
    profile_id: UUID,
    certificate_id: UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    service: CompetencyService = Depends(get_competency_service),
):
    try:
        await validate_and_scan_upload(service.db, file, "CERTIFICATE")

    except ValueError as exc:
        raise AppException(
            str(exc),
            status_code=413,
        ) from exc

    content = await file.read()

    # Run in a worker thread: a slow or stuck file storage must not block
    # every other request.
    return await run_in_threadpool(
        service.upload_certificate_file,
        profile_id=profile_id,
        certificate_id=certificate_id,
        file_name=file.filename or "certificate",
        content_type=file.content_type,
        content=content,
        current_user=current_user,
    )


# =========================================================
# SUBMIT PROFESSIONAL PROFILE FOR ADMIN APPROVAL
# =========================================================

@router.post(
    "/professional/{profile_id}/submit",
    response_model=ProfessionalProfileSubmitResponse,
)
def submit_my_professional_profile(
    profile_id: UUID,
    current_user: User = Depends(get_current_user),
    service: CompetencyService = Depends(get_competency_service),
):
    return service.submit_profile(
        profile_id=profile_id,
        current_user=current_user,
    )


# =========================================================
# DELETE PROFESSIONAL PROFILE
# =========================================================

@router.delete(
    "/professional/{profile_id}",
    response_model=ProfessionalProfileDeleteResponse,
)
def delete_my_professional_profile(
    profile_id: UUID,
    current_user: User = Depends(get_current_user),
    service: CompetencyService = Depends(get_competency_service),
):
    return service.delete_profile(
        profile_id=profile_id,
        current_user=current_user,
    )


# =========================================================
# ST-056 - ADMIN REVIEW OF A SITE ENGINEER'S PROFESSIONAL PROFILE
# Professional-profile review is granted by permission, not by role name.
# =========================================================

admin_router = APIRouter(
    prefix="/api/users",
    tags=["Site Engineer Professional Profile - Admin Review"],
)


@admin_router.get(
    "/{user_id}/professional-profile",
    response_model=AdminProfessionalProfileResponse,
)
def get_user_professional_profile(
    user_id: UUID,
    current_user: User = Depends(require_permission("USERS_PROFESSIONAL_PROFILE_VIEW")),
    service: CompetencyService = Depends(get_competency_service),
):
    return service.get_profile_for_admin(
        user_id=user_id,
        current_user=current_user,
    )


@admin_router.get(
    "/{user_id}/professional-profile/certificate",
    responses={200: {"content": {"application/octet-stream": {}}}},
)
def get_user_professional_certificate(
    user_id: UUID,
    current_user: User = Depends(require_permission("USERS_PROFESSIONAL_CERTIFICATE_VIEW")),
    service: CompetencyService = Depends(get_competency_service),
):
    content, media_type, file_name = service.get_certificate_for_admin(
        user_id=user_id,
        current_user=current_user,
    )

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f"inline; filename*=UTF-8''{quote(file_name)}"
            ),
            "Cache-Control": "no-store",
        },
    )


@admin_router.get(
    "/{user_id}/professional-profile/certificates/{certificate_id}/file",
    responses={200: {"content": {"application/octet-stream": {}}}},
)
def get_user_professional_certificate_file(
    user_id: UUID,
    certificate_id: UUID,
    current_user: User = Depends(require_permission("USERS_PROFESSIONAL_CERTIFICATE_FILE_VIEW")),
    service: CompetencyService = Depends(get_competency_service),
):
    content, media_type, file_name = service.get_certificate_file_for_admin(
        user_id=user_id,
        certificate_id=certificate_id,
        current_user=current_user,
    )

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f"inline; filename*=UTF-8''{quote(file_name)}"
            ),
            "Cache-Control": "no-store",
        },
    )


@admin_router.post(
    "/{user_id}/professional-profile/review",
    response_model=ProfessionalProfileReviewResponse,
)
def review_user_professional_profile(
    user_id: UUID,
    payload: ProfessionalProfileReviewRequest,
    current_user: User = Depends(require_permission("USERS_PROFESSIONAL_PROFILE_REVIEW_CREATE")),
    service: CompetencyService = Depends(get_competency_service),
):
    return service.review_profile(
        user_id=user_id,
        decision=payload.decision,
        reason=payload.reason,
        current_user=current_user,
    )
