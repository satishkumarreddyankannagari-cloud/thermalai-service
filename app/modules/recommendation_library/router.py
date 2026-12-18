from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.recommendation_library.schemas import (
    ApplicationDefectClassResponse,
    RecommendationLibraryCreate,
    RecommendationLibraryDeleteResponse,
    RecommendationLibraryListResponse,
    RecommendationLibraryResponse,
    RecommendationLibraryStatusUpdate,
    RecommendationLibraryUpdate,
)
from app.modules.recommendation_library.service import RecommendationLibraryService
from app.modules.users.models import User

router = APIRouter(
    prefix="/api/recommendation-library",
    tags=["Recommendation Library"],
)


@router.get(
    "/placeholders",
    summary="List placeholders supported by approved recommendation text",
)
def list_recommendation_placeholders(
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_PLACEHOLDERS_VIEW")
    ),
):
    return RecommendationLibraryService.get_placeholder_catalog()


@router.get(
    "/defect-classes",
    response_model=list[ApplicationDefectClassResponse],
    summary="List actionable failure modes configured for an application type",
)
def list_application_defect_classes(
    application_type_id: UUID = Query(...),
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_OPTIONS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return RecommendationLibraryService(db).list_defect_classes_for_application(
        application_type_id
    )


@router.get(
    "/options",
    summary="List active recommendations matching application, failure mode and severity",
)
def list_matching_recommendation_options(
    application_type_id: UUID = Query(...),
    defect_class_id: UUID = Query(...),
    severity: str = Query(..., min_length=1, max_length=100),
    customer_id: UUID | None = Query(None),
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_OPTIONS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return RecommendationLibraryService(db).list_options(
        application_type_id=application_type_id,
        defect_class_id=defect_class_id,
        severity=severity,
        customer_id=customer_id,
    )


@router.get(
    "",
    response_model=RecommendationLibraryListResponse,
    summary="List recommendation library entries",
)
def list_recommendation_library(
    application_type_id: UUID | None = Query(None),
    defect_class_id: UUID | None = Query(None),
    severity: str | None = Query(None, max_length=100),
    customer_id: UUID | None = Query(None),
    include_inactive: bool = Query(False),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return RecommendationLibraryService(db).list_entries(
        application_type_id=application_type_id,
        defect_class_id=defect_class_id,
        severity=severity,
        customer_id=customer_id,
        include_inactive=include_inactive,
        skip=skip,
        limit=limit,
    )


@router.post(
    "",
    response_model=RecommendationLibraryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an approved recommendation library entry",
)
def create_recommendation_library_entry(
    data: RecommendationLibraryCreate,
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return RecommendationLibraryService(db).create_entry(data, current_user)


@router.delete(
    "/{entry_id}",
    response_model=RecommendationLibraryDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Soft-delete a recommendation while retaining its history",
)
def delete_recommendation_library_entry(
    entry_id: UUID,
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return RecommendationLibraryService(db).delete_entry(entry_id, current_user)


@router.get(
    "/{entry_id}",
    response_model=RecommendationLibraryResponse,
    summary="Get a recommendation library entry",
)
def get_recommendation_library_entry(
    entry_id: UUID,
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_DETAILS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return RecommendationLibraryService(db).get_entry(entry_id)


@router.put(
    "/{entry_id}",
    response_model=RecommendationLibraryResponse,
    summary="Update a recommendation and create a new version",
)
def update_recommendation_library_entry(
    entry_id: UUID,
    data: RecommendationLibraryUpdate,
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return RecommendationLibraryService(db).update_entry(entry_id, data, current_user)


@router.patch(
    "/{entry_id}/status",
    response_model=RecommendationLibraryResponse,
    summary="Activate or deactivate a recommendation",
)
def update_recommendation_library_status(
    entry_id: UUID,
    data: RecommendationLibraryStatusUpdate,
    current_user: User = Depends(
        require_permission("RECOMMENDATION_LIBRARY_STATUS_PATCH")
    ),
    db: Session = Depends(get_db),
):
    return RecommendationLibraryService(db).update_status(
        entry_id, data.is_active, current_user
    )
