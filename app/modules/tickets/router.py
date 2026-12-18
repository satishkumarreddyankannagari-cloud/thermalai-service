from uuid import UUID
from datetime import date as date_type

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi import Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from typing import Optional
from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.minio_client import get_file
from app.modules.tickets.schemas import (
    ExceptionRequestCreate,
    EngineerAcknowledgeRequest,
    EngineerConflictRequest,
    AdminExceptionDecision,
    TicketExceptionRequestResponse,
)
from app.modules.tickets.schemas import (
    TicketAssign,
    TicketReassign,
    TicketAttachmentResponse,
    TicketCameraAssign,
    TicketCameraOption,
    TicketCreate,
    TicketHistoryResponse,
    TicketReassignmentResponse,
    TicketListResponse,
    TicketResponse,
    TicketScheduleCreate,
    TicketScheduleUpdate,
    TicketScheduleResponse,
    TicketStatusUpdate,
    TicketSummaryResponse,
    TicketUpdate,
    TicketUnassignRequest,
    TicketRejectRequest
)
from app.modules.tickets.schemas import (
    TicketSLAResponse,
)
from app.modules.tickets.schemas import (
    ReadyToShareListResponse,
)
from app.modules.tickets.report_lifecycle_service import (
    ReportLifecycleService,
)
import logging
logger = logging.getLogger(__name__)
from app.modules.tickets.service import TicketService
from app.modules.users.models import User
from app.modules.upload_policies.service import validate_and_scan_upload
import hashlib
from fastapi import File, HTTPException, UploadFile, Depends
from sqlalchemy.orm import Session
from app.core.dependencies import (
    get_current_user,
    require_permission,
    require_admin,
)

router = APIRouter(
    prefix="/api/tickets",
    tags=["Tickets"],
)


# =========================================================
# CREATE TICKET  (multipart/form-data — attachments optional)
# =========================================================

@router.post(
    "",
    response_model=TicketResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_ticket(
    client_id: UUID                       = Form(...),
    site_id: UUID                         = Form(...),
    title: str                            = Form(..., min_length=1, max_length=255),
    priority: str                         = Form(..., min_length=1, max_length=20),
    asset_ids: list[UUID]                 = Form(...),
    scope_note: Optional[str]             = Form(default=None),
    due_date: str                          = Form(...),   # "YYYY-MM-DD"
    application_types: Optional[list[str]] = Form(default=None),
    camera_profile_id: Optional[UUID]     = Form(default=None),
    files: list[UploadFile]               = File(default=[]),
    current_user: User = Depends(
        require_permission("TICKETS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    for uploaded_file in files:
        await validate_and_scan_upload(db, uploaded_file, "TICKET_ATTACHMENT")
    try:
        parsed_due_date = date_type.fromisoformat(due_date)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail="due_date must be in YYYY-MM-DD format",
        )

    data = TicketCreate(
        client_id=client_id,
        site_id=site_id,
        title=title,
        priority=priority,
        asset_ids=asset_ids,
        scope_note=scope_note,
        due_date=parsed_due_date,
        application_types=application_types,
        camera_profile_id=camera_profile_id,
    )

    return TicketService(db).create_ticket(
        current_user=current_user,
        data=data,
        files=files if files else [],
    )


# =========================================================
# GET ALL TICKETS
# =========================================================

@router.get(
    "",
    response_model=TicketListResponse,
)
def get_tickets(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = Query(default=None, min_length=1),
    client_id: UUID | None = Query(default=None),
    status: str | None = Query(default=None),
    current_user: User = Depends(
        require_permission("TICKETS_VIEW_ALL")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_tickets(
        current_user=current_user,
        page=page,
        page_size=page_size,
        search=search,
        client_id=client_id,
        status=status,
    )


@router.get(
    "/camera-profiles",
    response_model=list[TicketCameraOption],
)
def list_ticket_camera_profiles(
    current_user: User = Depends(require_permission("TICKETS_CAMERA_PROFILES_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return TicketService(db).list_approved_camera_profiles(current_user)


# =========================================================
# SEARCH TICKETS
# =========================================================

@router.get(
    "/search",
    response_model=list[TicketResponse],
)
def search_tickets(
    search: str = Query(..., min_length=1),
    current_user: User = Depends(
        require_permission("TICKETS_SEARCH")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).search_tickets(
        current_user=current_user,
        search=search,
    )


# =========================================================
# GET TICKET SUMMARY
#
# IMPORTANT:
# This must come BEFORE /{ticket_id}
# =========================================================

@router.get(
    "/summary",
    response_model=TicketSummaryResponse,
)
def get_ticket_summary(
    current_user: User = Depends(
        require_permission("TICKETS_SUMMARY_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_ticket_summary(
        current_user=current_user,
    )

@router.get(
    "/my-tickets",
    response_model=TicketListResponse,
)
def get_my_tickets(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = Query(default=None, min_length=1),
    client_id: UUID | None = Query(default=None),
    status: str | None = Query(default=None),
    current_user: User = Depends(
        require_permission("MY_TICKETS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_my_tickets(
        current_user=current_user,
        page=page,
        page_size=page_size,
        search=search,
        client_id=client_id,
        status=status,
    )

# =========================================================
# GET ALL SCHEDULES
# =========================================================

@router.get(
    "/schedules",
    response_model=list[TicketScheduleResponse],
)
def get_all_schedules(
    mine: bool = Query(False, description="Only visits assigned to the signed-in engineer"),
    current_user: User = Depends(
        require_permission("TICKETS_SCHEDULE_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_all_schedules(
        current_user=current_user,
        mine=mine,
    )

@router.post(
    "/{ticket_id}/exception-request",
    response_model=TicketExceptionRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_exception_request(
    ticket_id: UUID,
    data: ExceptionRequestCreate,
    current_user: User = Depends(
        require_permission("TICKETS_STATUS")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).create_exception_request(
        current_user=current_user,
        ticket_id=ticket_id,
        data=data,
    )


@router.get(
    "/{ticket_id}/exception-request",
    response_model=TicketExceptionRequestResponse | None,
)
def get_exception_request(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_EXCEPTION_REQUEST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_exception_request(
        current_user=current_user,
        ticket_id=ticket_id,
    )

@router.get(
    "/{ticket_id}/exception-requests",
    response_model=list[TicketExceptionRequestResponse],
)
def get_exception_requests(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_EXCEPTION_REQUESTS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_exception_requests(
        current_user=current_user,
        ticket_id=ticket_id,
    )
@router.post(
    "/{ticket_id}/exception-request/acknowledge",
    response_model=TicketExceptionRequestResponse,
)
def acknowledge_exception_request(
    ticket_id: UUID,
    data: EngineerAcknowledgeRequest,
    current_user: User = Depends(
        require_permission("TICKETS_EXCEPTION_REQUEST_ACKNOWLEDGE_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).acknowledge_exception_request(
        current_user=current_user,
        ticket_id=ticket_id,
        data=data,
    )


@router.post(
    "/{ticket_id}/exception-request/report-conflict",
    response_model=TicketExceptionRequestResponse,
)
def report_exception_conflict(
    ticket_id: UUID,
    data: EngineerConflictRequest,
    current_user: User = Depends(
        require_permission("TICKETS_EXCEPTION_REQUEST_REPORT_CONFLICT_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).report_exception_conflict(
        current_user=current_user,
        ticket_id=ticket_id,
        data=data,
    )


@router.post(
    "/{ticket_id}/exception-request/admin-decision",
    response_model=TicketExceptionRequestResponse,
)
def decide_exception_request(
    ticket_id: UUID,
    data: AdminExceptionDecision,
    current_user: User = Depends(
        require_permission("TICKETS_EXCEPTION_REQUEST_ADMIN_DECISION_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).decide_exception_request(
        current_user=current_user,
        ticket_id=ticket_id,
        data=data,
    )


# =========================================================
# GET TICKET BY ID
# =========================================================

@router.get(
    "/{ticket_id}",
    response_model=TicketResponse,
)
def get_ticket(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    ticket = TicketService(db).get_ticket(
        current_user=current_user,
        ticket_id=ticket_id,
    )

    return TicketService(db)._to_response(
        ticket
    )

# =========================================================
# CREATE TICKET SCHEDULE
# =========================================================

@router.post(
    "/{ticket_id}/schedule",
    response_model=TicketScheduleResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_schedule(
    ticket_id: UUID,
    data: TicketScheduleCreate,
    current_user: User = Depends(
        require_permission("TICKETS_SCHEDULE_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).create_schedule(
        current_user=current_user,
        ticket_id=ticket_id,
        data=data,
    )

# =========================================================
# UPDATE TICKET SCHEDULE (RESCHEDULE)
# =========================================================

@router.put(
    "/{ticket_id}/schedule",
    response_model=TicketScheduleResponse,
)
def update_schedule(
    ticket_id: UUID,
    data: TicketScheduleUpdate,
    current_user: User = Depends(
        require_permission("TICKETS_SCHEDULE_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).reschedule(
        current_user=current_user,
        ticket_id=ticket_id,
        data=data,
    )


# =========================================================
# GET TICKET SCHEDULE
# =========================================================

@router.get(
    "/{ticket_id}/schedule",
    response_model=TicketScheduleResponse,
)
def get_schedule(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_SCHEDULE_VIEW_2")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_schedule(
        current_user=current_user,
        ticket_id=ticket_id,
    )


# =========================================================
# GET TICKET HISTORY
# =========================================================

@router.get(
    "/{ticket_id}/history",
    response_model=list[TicketHistoryResponse],
)
def get_ticket_history(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_VIEW_HISTORY")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_ticket_history(
        current_user=current_user,
        ticket_id=ticket_id,
    )


# ST-056: reassignment records (who, from, to, why, when)
@router.get(
    "/{ticket_id}/reassignments",
    response_model=list[TicketReassignmentResponse],
)
def get_ticket_reassignments(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_VIEW_HISTORY")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_ticket_reassignments(
        current_user=current_user,
        ticket_id=ticket_id,
    )

@router.post(
    "/{ticket_id}/attachments",
    response_model=TicketAttachmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_ticket_attachment(
    ticket_id: UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(
        require_permission("TICKETS_ATTACHMENT_UPLOAD")
    ),
    db: Session = Depends(get_db),
):
    # 1. Scan before processing or storing the attachment.
    await validate_and_scan_upload(db, file, "TICKET_ATTACHMENT")

    # 2. Calculate SHA-256.
    await file.seek(0)
    file_data = await file.read()

    if not file_data:
        raise HTTPException(
            status_code=400,
            detail="The uploaded file is empty.",
        )

    scan_sha256 = hashlib.sha256(file_data).hexdigest()

    # 3. Reset the file for the existing service.
    await file.seek(0)

    # 4. Keep the existing service flow unchanged.
    return TicketService(db).upload_attachment(
        current_user=current_user,
        ticket_id=ticket_id,
        file=file,
    )

# =========================================================
# GET TICKET ATTACHMENTS
# =========================================================


@router.get(
    "/{ticket_id}/attachments",
    response_model=list[TicketAttachmentResponse],
)
def get_ticket_attachments(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_ATTACHMENT_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_ticket_attachments(
        current_user=current_user,
        ticket_id=ticket_id,
    )



# =========================================================
# DOWNLOAD TICKET ATTACHMENT
# =========================================================


@router.get("/{ticket_id}/attachments/{attachment_id}")
def download_ticket_attachment(
    ticket_id: UUID,
    attachment_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_ATTACHMENT_DOWNLOAD")
    ),
    db: Session = Depends(get_db),
):
    attachment = TicketService(db).get_attachment(
        current_user=current_user,
        ticket_id=ticket_id,
        attachment_id=attachment_id,
    )

    try:
        file = get_file(attachment.storage_path)

        return StreamingResponse(
            file.stream(32 * 1024),
            media_type=(
                attachment.mime_type
                or "application/octet-stream"
            ),
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{attachment.file_name}"'
                )
            },
        )

    except Exception:
        logger.exception(
            "Failed to download ticket attachment | "
            "ticket_id=%s | attachment_id=%s",
            ticket_id,
            attachment_id,
        )

        raise AppException(
            "Unable to retrieve attachment",
            status_code=500,
        )
# Delete attachment of a ticket
@router.delete(
    "/{ticket_id}/attachments/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_ticket_attachment(
    ticket_id: UUID,
    attachment_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_ATTACHMENT_DELETE")
    ),
    db: Session = Depends(get_db),
):
    TicketService(db).delete_attachment(
        current_user=current_user,
        ticket_id=ticket_id,
        attachment_id=attachment_id,
    )


# =========================================================
# DELETE TICKET  (cascades all related data)
# =========================================================

@router.delete(
    "/{ticket_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_ticket(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_DELETE")
    ),
    db: Session = Depends(get_db),
):
    TicketService(db).delete_ticket(
        current_user=current_user,
        ticket_id=ticket_id,
    )




# =========================================================
# UPDATE TICKET
# =========================================================

@router.put(
    "/{ticket_id}",
    response_model=TicketResponse,
)
def update_ticket(
    ticket_id: UUID,
    data: TicketUpdate,
    current_user: User = Depends(
        require_permission("TICKETS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).update_ticket(
        current_user=current_user,
        ticket_id=ticket_id,
        data=data,
    )


@router.post(
    "/{ticket_id}/camera",
    response_model=TicketResponse,
)
def assign_ticket_camera(
    ticket_id: UUID,
    data: TicketCameraAssign,
    current_user: User = Depends(require_permission("TICKETS_CAMERA_ASSIGN_CREATE")),
    db: Session = Depends(get_db),
):
    return TicketService(db).assign_camera(
        current_user=current_user,
        ticket_id=ticket_id,
        camera_profile_id=data.camera_profile_id,
    )


# =========================================================
# ASSIGN SITE ENGINEER
# =========================================================

@router.post(
    "/{ticket_id}/assign",
    response_model=TicketResponse,
)
def assign_site_engineer(
    ticket_id: UUID,
    data: TicketAssign,
    current_user: User = Depends(
        require_permission("TICKETS_ASSIGN")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).assign_site_engineer(
        current_user=current_user,
        ticket_id=ticket_id,
        site_engineer_id=data.site_engineer_id,
    )


# =========================================================
# ST-056 - REASSIGN TICKET TO ANOTHER SITE ENGINEER
# =========================================================

@router.post(
    "/{ticket_id}/reassign",
    response_model=TicketResponse,
)
def reassign_site_engineer(
    ticket_id: UUID,
    data: TicketReassign,
    current_user: User = Depends(
        require_admin
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).reassign_site_engineer(
        current_user=current_user,
        ticket_id=ticket_id,
        site_engineer_id=data.site_engineer_id,
        reason=data.reason,
    )


# =========================================================
# UPDATE TICKET STATUS
# =========================================================

@router.put(
    "/{ticket_id}/status",
    response_model=TicketResponse,
)
def update_ticket_status(
    ticket_id: UUID,
    data: TicketStatusUpdate,
    current_user: User = Depends(
        require_permission("TICKETS_STATUS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).update_status(
        current_user=current_user,
        ticket_id=ticket_id,
        status_id=data.status_id,
        action=data.action,
        reason=data.reason,
    )


# =========================================================
# ACCEPT TICKET
# =========================================================

@router.post(
    "/{ticket_id}/accept",
    response_model=TicketResponse,
)
def accept_ticket(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_ACCEPT")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).accept_ticket(
        current_user=current_user,
        ticket_id=ticket_id,
    )

# =========================================================
# REJECT TICKET ASSIGNMENT
# =========================================================
 
@router.post(
    "/{ticket_id}/reject",
    response_model=TicketResponse,
)
def reject_ticket(
    ticket_id: UUID,
    data: TicketRejectRequest,
    current_user: User = Depends(
        require_permission("TICKETS_REJECT")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).reject_ticket(
        current_user=current_user,
        ticket_id=ticket_id,
        reason=data.reason,
    )
 
 
# =========================================================
# RELEASE / UNASSIGN TICKET
# =========================================================
 
@router.post(
    "/{ticket_id}/unassign",
    response_model=TicketResponse,
)
def unassign_ticket(
    ticket_id: UUID,
    data: TicketUnassignRequest,
    current_user: User = Depends(
        require_permission("TICKETS_UNASSIGN")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).unassign_ticket(
        current_user=current_user,
        ticket_id=ticket_id,
        reason=data.reason,
    )

# =========================================================
# GET TICKET SLA
# =========================================================

@router.get(
    "/{ticket_id}/sla",
    response_model=TicketSLAResponse,
)
def get_ticket_sla(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_SLA_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return TicketService(db).get_ticket_sla(
        current_user=current_user,
        ticket_id=ticket_id,
    )


# REPT-07: reports ready to share (admin)

@router.get(
    "/reports/ready-to-share",
    response_model=ReadyToShareListResponse,
    summary="Approved tickets whose reports can be shared with the customer",
)
def list_reports_ready_to_share(
    current_user: User = Depends(
        require_permission("TICKETS_SHARE_REPORT")
    ),
    db: Session = Depends(get_db),
):
    return ReportLifecycleService(db).list_ready_to_share(
        current_user=current_user,
    )


# REPT-07: share report, APPROVED -> AWAITING_CUSTOMER_ACKNOWLEDGEMENT

@router.post(
    "/{ticket_id}/share-report",
    response_model=TicketResponse,
    summary="Share the approved inspection report(s) of a ticket with the customer",
)
def share_ticket_report(
    ticket_id: UUID,
    current_user: User = Depends(
        require_permission("TICKETS_SHARE_REPORT_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return ReportLifecycleService(db).share_report(
        current_user=current_user,
        ticket_id=ticket_id,
    )


# REPT-07: customer acknowledges, -> CLOSED. No body: user and time come from the server.

@router.post(
    "/{ticket_id}/acknowledge",
    response_model=TicketResponse,
    summary="Customer acknowledges receipt of the shared report",
)
def acknowledge_ticket_report(
    ticket_id: UUID,
    request: Request,
    current_user: User = Depends(
        require_permission("TICKETS_ACKNOWLEDGE_REPORT")
    ),
    db: Session = Depends(get_db),
):
    return ReportLifecycleService(db).acknowledge_report(
        current_user=current_user,
        ticket_id=ticket_id,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
