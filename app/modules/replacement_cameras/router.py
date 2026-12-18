from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.replacement_cameras.schemas import (
    CreateReplacementCameraRequest,
    RejectReplacementCameraRequest,
    ReplacementCameraRequestResponse,
    ReplacementCameraRequestStatus,
)
from app.modules.replacement_cameras.service import ReplacementCameraService
from app.modules.users.models import User


ticket_router = APIRouter(
    prefix="/api/tickets",
    tags=["Ticket Replacement Camera Requests"],
)
admin_router = APIRouter(
    prefix="/api/replacement-camera-requests",
    tags=["Replacement Camera Requests"],
)


@ticket_router.post(
    "/{ticket_id}/replacement-camera-requests",
    response_model=ReplacementCameraRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_replacement_camera_request(
    ticket_id: UUID,
    data: CreateReplacementCameraRequest,
    current_user: User = Depends(require_permission("TICKETS_REPLACEMENT_CAMERA_CREATE")),
    db: Session = Depends(get_db),
):
    return ReplacementCameraService(db).create_for_ticket(
        ticket_id=ticket_id,
        data=data,
        current_user=current_user,
    )


@ticket_router.get(
    "/{ticket_id}/replacement-camera-requests",
    response_model=list[ReplacementCameraRequestResponse],
)
def list_ticket_replacement_camera_requests(
    ticket_id: UUID,
    current_user: User = Depends(require_permission("TICKETS_REPLACEMENT_CAMERA_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return ReplacementCameraService(db).list_for_ticket(
        ticket_id=ticket_id,
        current_user=current_user,
    )


@admin_router.get(
    "",
    response_model=list[ReplacementCameraRequestResponse],
)
def list_replacement_camera_requests_for_admin(
    status_filter: ReplacementCameraRequestStatus | None = Query(default=None, alias="status"),
    current_user: User = Depends(require_permission("TICKETS_REPLACEMENT_CAMERA_ADMIN_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return ReplacementCameraService(db).list_for_admin(
        current_user=current_user,
        status_filter=status_filter,
    )


@admin_router.get(
    "/{request_id}",
    response_model=ReplacementCameraRequestResponse,
)
def get_replacement_camera_request(
    request_id: UUID,
    current_user: User = Depends(require_permission("TICKETS_REPLACEMENT_CAMERA_ADMIN_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return ReplacementCameraService(db).get_for_admin(
        request_id=request_id,
        current_user=current_user,
    )


@admin_router.patch(
    "/{request_id}/approve",
    response_model=ReplacementCameraRequestResponse,
)
def approve_replacement_camera_request(
    request_id: UUID,
    current_user: User = Depends(require_permission("TICKETS_REPLACEMENT_CAMERA_APPROVE_PATCH")),
    db: Session = Depends(get_db),
):
    return ReplacementCameraService(db).approve(
        request_id=request_id,
        current_user=current_user,
    )


@admin_router.patch(
    "/{request_id}/reject",
    response_model=ReplacementCameraRequestResponse,
)
def reject_replacement_camera_request(
    request_id: UUID,
    data: RejectReplacementCameraRequest,
    current_user: User = Depends(require_permission("TICKETS_REPLACEMENT_CAMERA_REJECT_PATCH")),
    db: Session = Depends(get_db),
):
    return ReplacementCameraService(db).reject(
        request_id=request_id,
        data=data,
        current_user=current_user,
    )
