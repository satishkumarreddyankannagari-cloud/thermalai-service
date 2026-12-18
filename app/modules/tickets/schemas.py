from datetime import date, datetime
from uuid import UUID
from pydantic import BaseModel, Field, field_validator,model_validator
from typing import Literal
# =========================================================
# CREATE TICKET
# =========================================================

class TicketCreate(BaseModel):
    client_id: UUID

    site_id: UUID

    title: str = Field(
        ...,
        min_length=1,
        max_length=255,
    )

    scope_note: str | None = Field(
        default=None,
        min_length=1,
    )

    priority: str = Field(
        ...,
        min_length=1,
        max_length=20,
    )

    due_date: date

    application_types: list[str] | None = None

    camera_profile_id: UUID | None = None

    asset_ids: list[UUID] = Field(
        ...,
        min_length=1,
    )


# =========================================================
# UPDATE TICKET
# =========================================================

class TicketUpdate(BaseModel):
    client_id: UUID | None = None

    site_id: UUID | None = None

    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
    )

    scope_note: str | None = Field(
        default=None,
        min_length=1,
    )

    priority: str | None = Field(
        default=None,
        min_length=1,
        max_length=20,
    )

    due_date: date | None = None

    application_types: list[str] | None = None

    camera_profile_id: UUID | None = None

    asset_ids: list[UUID] | None = Field(
        default=None,
        min_length=1,
    )


class TicketCameraAssign(BaseModel):
    camera_profile_id: UUID


class TicketCameraOption(BaseModel):
    id: UUID
    manufacturer: str
    model: str
    resolution_width: int
    resolution_height: int
    default_emissivity: float
    display_name: str
    is_default: bool = False


# =========================================================
# ASSIGN SITE ENGINEER
# =========================================================

class TicketAssign(BaseModel):
    site_engineer_id: UUID


# ST-056 - reassignment requires a reason (recorded + sent to both engineers)
class TicketReassign(BaseModel):
    site_engineer_id: UUID
    reason: str = Field(
        ...,
        min_length=1,
        max_length=500,
    )


# =========================================================
# UPDATE TICKET STATUS
# =========================================================

class TicketStatusUpdate(BaseModel):
    action: Literal["CHANGE_STATUS", "HOLD", "RESUME", "CANCEL"] = "CHANGE_STATUS"
    status_id: UUID | None = None
    reason: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_action(self):
        if self.action == "CHANGE_STATUS" and self.status_id is None:
            raise ValueError("status_id is required for CHANGE_STATUS")

        if self.action in {"HOLD", "CANCEL"} and not (
            self.reason and self.reason.strip()
        ):
            raise ValueError("A reason is required for HOLD and CANCEL")

        return self
# =========================================================
# ASSET INFO (id + name, used inside TicketResponse)
# =========================================================

class AssetInfo(BaseModel):
    id: UUID
    name: str


# =========================================================
# TICKET RESPONSE
# =========================================================

class TicketResponse(BaseModel):
    id: UUID

    ticket_number: str

    # ── customer who raised the ticket ──
    customer_user_id: UUID
    customer_user_name: str | None = None

    # ── client ──
    client_id: UUID
    client_name: str | None = None

    # ── site ──
    site_id: UUID
    site_name: str | None = None

    title: str

    scope_note: str | None

    priority: str

    due_date: date | None

    application_types: list[str] | None

    camera_profile_id: UUID | None = None
    camera_profile_name: str | None = None
    camera_resolution: str | None = None
    camera_default_emissivity: float | None = None

    # ── assets (id + name only — no raw id list) ──
    assets: list[AssetInfo] = []

    # ── assigned engineer ──
    assigned_site_engineer_id: UUID | None
    assigned_site_engineer_name: str | None = None

    status: str

    attachments: list["TicketAttachmentResponse"] = []

    created_at: datetime

    updated_at: datetime | None

    is_deleted: bool

    deleted_at: datetime | None

    # ── REPT-07: report lifecycle (optional, additive) ──
    report_shared_at: datetime | None = None
    acknowledged_by_id: UUID | None = None
    acknowledged_by_name: str | None = None
    acknowledged_by_email: str | None = None
    acknowledged_at: datetime | None = None     # UTC, timezone-aware
    revisit_required: bool = False


class TicketListResponse(BaseModel):
    items: list[TicketResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


# =========================================================
# CLIENT TICKET SUMMARY
# =========================================================

class ClientTicketSummary(BaseModel):
    client_id: UUID

    client_name: str

    total_tickets: int

    completed_tickets: int

    remaining_tickets: int


# =========================================================
# TICKET SUMMARY RESPONSE
# =========================================================

class TicketSummaryResponse(BaseModel):
    total_tickets: int

    completed_tickets: int

    remaining_tickets: int

    clients: list[ClientTicketSummary]

class TicketRejectRequest(BaseModel):
    reason: str = Field(
        ...,
        min_length=1,
        max_length=500,
    )


class TicketUnassignRequest(BaseModel):
    reason: str = Field(
        ...,
        min_length=1,
        max_length=500,
    )
# =========================================================
# TICKET SCHEDULE CREATE
# =========================================================

class TicketScheduleCreate(BaseModel):
    scheduled_at: datetime

    description: str | None = Field(
        default=None,
        min_length=1,
    )

# =========================================================
# TICKET SCHEDULE UPDATE (RESCHEDULE)
# =========================================================

class TicketScheduleUpdate(BaseModel):
    scheduled_at: datetime | None = None

    # Kept for backward compatibility. The reschedule drawer does not
    # send this field, so the existing schedule description remains intact.
    description: str | None = Field(
        default=None,
        min_length=1,
    )

    # Required explanation for the reschedule; stored in the audit message only.
    reason: str = Field(
        ...,
        min_length=1,
        max_length=500,
    )



# =========================================================
# TICKET SCHEDULE RESPONSE
# =========================================================

class TicketScheduleChange(BaseModel):
    id: UUID
    previous_scheduled_at: datetime
    scheduled_at: datetime
    reason: str
    changed_by: str | None
    changed_at: datetime


class TicketScheduleResponse(BaseModel):
    history: list[TicketScheduleChange] = Field(default_factory=list)
    ticket_status: str | None = None
    visit_completed: bool = False

    id: UUID

    schedule_number: str | None = None

    ticket_id: UUID
    ticket_number: str | None = None
    ticket_title: str | None = None

    scheduled_at: datetime

    description: str | None

    created_by: UUID
    created_by_name: str | None = None

    created_at: datetime

    updated_at: datetime | None


# =========================================================
# TICKET HISTORY RESPONSE
# =========================================================

class TicketHistoryResponse(BaseModel):
    id: UUID

    ticket_id: UUID
    ticket_number: str | None = None
    ticket_title: str | None = None

    from_status_id: UUID | None
    from_status_name: str | None = None

    to_status_id: UUID
    to_status_name: str | None = None

    changed_by: UUID
    changed_by_name: str | None = None

    changed_at: datetime
    reason: str | None = None


# =========================================================
# ST-056 - TICKET REASSIGNMENT RESPONSE
# =========================================================

class TicketReassignmentResponse(BaseModel):
    id: UUID
    ticket_id: UUID
    history_id: UUID | None = None

    from_assignee_id: UUID | None = None
    from_assignee_name: str | None = None

    to_assignee_id: UUID
    to_assignee_name: str | None = None

    reason: str

    reassigned_by: UUID
    reassigned_by_name: str | None = None

    reassigned_at: datetime


# =========================================================
# TICKET ATTACHMENT RESPONSE
# =========================================================

class TicketAttachmentResponse(BaseModel):
    id: UUID
    ticket_id: UUID
    file_name: str
    file_type: str | None
    file_size: int | None
    storage_key: str
    uploaded_by: UUID
    created_at: datetime
    updated_at: datetime
    is_deleted: bool
    deleted_at: datetime | None

# Ticket SLA Response
class TicketSLAMilestoneResponse(BaseModel):
    status: str

    start_at: datetime | None = None
    end_at: datetime | None = None
    deadline_at: datetime | None = None

    elapsed_hours: float | None = None
    limit_hours: int | None = None

    remaining_hours: float | None = None
    breach_hours: float | None = None


class TicketSLAResponse(BaseModel):
    ticket_id: UUID
    ticket_number: str

    time_to_accept: TicketSLAMilestoneResponse
    time_to_visit: TicketSLAMilestoneResponse
    time_to_report: TicketSLAMilestoneResponse

class ExceptionRequestCreate(BaseModel):
    action: Literal["HOLD", "CANCEL"]
    reason: str = Field(..., min_length=1, max_length=2000)


class EngineerAcknowledgeRequest(BaseModel):
    remarks: str | None = Field(default=None, max_length=2000)


class EngineerConflictRequest(BaseModel):
    conflict_type: Literal[
        "VISIT_SCHEDULED",
        "TRAVELLING",
        "INSPECTION_IN_PROGRESS",
        "VISIT_COMPLETED",
    ]
    reason: str = Field(..., min_length=1, max_length=2000)


class AdminExceptionDecision(BaseModel):
    decision: Literal["PROCEED", "WITHDRAW"]
    reason: str = Field(..., min_length=1, max_length=2000)


class TicketExceptionRequestResponse(BaseModel):
    id: UUID
    ticket_id: UUID
    requested_action: str
    previous_status: str
    request_reason: str
    request_status: str
    requested_by: UUID
    requested_at: datetime
    acknowledged_by: UUID | None = None
    acknowledged_at: datetime | None = None
    conflict_type: str | None = None
    conflict_reason: str | None = None
    conflict_reported_by: UUID | None = None
    conflict_reported_at: datetime | None = None
    admin_decision: str | None = None
    admin_decision_reason: str | None = None
    decided_by: UUID | None = None
    decided_at: datetime | None = None
    visit_completed_at: datetime | None = None

    class Config:
        from_attributes = True


# =========================================================
# REPT-07: REPORTS READY TO SHARE (admin)
# =========================================================

class ReadyToShareInspection(BaseModel):
    id: UUID
    inspection_number: str
    asset_id: UUID
    asset_name: str | None = None
    asset_code: str | None = None
    application_type: str
    status: str
    approved_by: str | None = None
    approved_at: datetime | None = None


class ReadyToShareTicket(BaseModel):
    id: UUID
    ticket_number: str
    title: str
    client_id: UUID
    client_name: str | None = None
    site_id: UUID
    site_name: str | None = None
    customer_user_id: UUID
    customer_user_name: str | None = None
    status: str
    approved_at: datetime | None = None
    can_share: bool
    blocked_reason: str | None = None
    inspections: list[ReadyToShareInspection] = []


class ReadyToShareListResponse(BaseModel):
    tickets: list[ReadyToShareTicket]
    total: int

