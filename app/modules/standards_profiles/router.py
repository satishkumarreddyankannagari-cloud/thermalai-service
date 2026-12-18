from uuid import UUID

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.configuration_versioning.schemas import ConfigVersionDiffResponse
from app.modules.standards_profiles.schemas import (
    StandardsProfileApprove,
    StandardsProfileChange,
    StandardsProfileCreate,
    StandardsProfilePage,
    StandardsProfileResponse,
    StandardsProfileRestore,
    StandardsProfileRestoreIntoDraft,
    StandardsProfileUpdate,
    StandardsVersionListItem,
)
from app.modules.standards_profiles.service import StandardsProfileService
from app.modules.users.models import User
from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

router = APIRouter(
    prefix="/api/config/standards-profiles",
    tags=["Standards Profiles"],
)


@router.get("", response_model=StandardsProfilePage)
def list_profiles(
    severity_profile_id: UUID | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    _user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).list_profiles(severity_profile_id, offset, limit)


@router.get("/by-severity-profile/{severity_profile_id}/versions",
            response_model=list[StandardsVersionListItem])
def list_versions(
    severity_profile_id: UUID,
    _user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_HISTORY_VIEW")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).list_versions(severity_profile_id)


@router.get("/compare", response_model=ConfigVersionDiffResponse)
def compare_versions(
    from_version_id: UUID,
    to_version_id: UUID,
    _user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_HISTORY_VIEW")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).compare_versions(from_version_id, to_version_id)


@router.get("/{version_id}", response_model=StandardsProfileResponse)
def get_version(
    version_id: UUID,
    _user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).get_detail(version_id)


@router.get("/{version_id}/history", response_model=list[StandardsProfileChange])
def get_history(
    version_id: UUID,
    _user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_HISTORY_VIEW")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).history(version_id)


@router.post("", response_model=StandardsProfileResponse, status_code=201)
def create_draft(
    data: StandardsProfileCreate,
    user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_CREATE")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).create(data, user)


@router.put("/{version_id}", response_model=StandardsProfileResponse)
def update_draft(
    version_id: UUID,
    data: StandardsProfileUpdate,
    user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_UPDATE")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).update(version_id, data, user)

@router.delete(
    "/{version_id}/draft",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Discard a standards profile draft",
)
def discard_draft(
    version_id: UUID,
    expected_edit_number: int = Query(..., ge=1),
    user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_UPDATE")),
    db: Session = Depends(get_db),
) -> Response:
    StandardsProfileService(db).discard_draft(
        version_id,
        expected_edit_number,
        user,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{version_id}/approve", response_model=StandardsProfileResponse)
def approve_version(
    version_id: UUID,
    data: StandardsProfileApprove,
    user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_APPROVE")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).approve(
        version_id, data.expected_edit_number, user
    )

@router.post(
    "/{source_version_id}/restore",
    response_model=StandardsProfileResponse,
    status_code=201,
)
def restore_to_new_draft(
    source_version_id: UUID,
    data: StandardsProfileRestore,
    user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_CREATE")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).restore_to_draft(
        source_version_id, data.effective_from, user,
    )


@router.put(
    "/{source_version_id}/restore/{draft_id}",
    response_model=StandardsProfileResponse,
)
def restore_into_draft(
    source_version_id: UUID,
    draft_id: UUID,
    data: StandardsProfileRestoreIntoDraft,
    user: User = Depends(require_permission("CONFIG_STANDARDS_PROFILES_UPDATE")),
    db: Session = Depends(get_db),
):
    return StandardsProfileService(db).restore_to_draft(
        source_version_id,
        data.effective_from,
        user,
        draft_id=draft_id,
        expected_edit_number=data.expected_edit_number,
    )
