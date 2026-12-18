import io
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

from fastapi import UploadFile
from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session, aliased

from app.modules.email_notifications.service import EmailService
from app.common.file_constants import FileParentType, FilePurpose
from app.common.utils import (
    generate_uuid,
    normalize_name,
    now_in_timezone,
    to_timezone,
    utc_now,
)
from app.core.access import (
    allowed_client_ids,
    allowed_site_ids,
    assert_site_visible,
    assigned_permissions,
    can_view_all,
    has_permission,
    is_admin_family,
    is_data_unrestricted,
)
from app.core.exceptions import (
    AppException,
    UnauthorizedException,
)
from app.core.minio_client import delete_file as minio_delete
from app.core.minio_client import upload_file
from app.modules.assets.repository import AssetRepository
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.models import ApplicationLog
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import (
    calculate_changes,
    model_to_audit_dict,
)
from app.modules.clients.repository import ClientRepository
from app.modules.configuration.models import TicketStatus
from app.modules.configuration.repository import (
    TicketWorkflowRepository,
)
from app.modules.contract_sla.repository import (
    ContractRepository,
    SLARepository,
)
from app.modules.email_notifications.templates import (
    site_visit_scheduled_template,
    ticket_assigned_template,
    ticket_reassigned_away_template,
    ticket_exception_decision_template,
    ticket_exception_request_template,
)
from app.modules.files.file_metadata_service import FileMetadataService
from app.modules.files.models import FileMaster
from app.modules.notifications.service import NotificationService
from app.modules.roles.models import Role
from app.modules.roles.repository import RoleRepository
from app.modules.sites.repository import SiteRepository
from app.modules.tickets.models import (
    Ticket,
    TicketExceptionRequest,
    TicketHistory,
    TicketReassignment,
    TicketSchedule,
)
from app.modules.tickets.repository import TicketRepository
from app.modules.tickets.revisit_service import revisit_pending
from app.modules.tickets.schemas import (
    AdminExceptionDecision,
    AssetInfo,
    ClientTicketSummary,
    EngineerAcknowledgeRequest,
    EngineerConflictRequest,
    ExceptionRequestCreate,
    TicketAttachmentResponse,
    TicketCameraOption,
    TicketCreate,
    TicketResponse,
    TicketScheduleChange,
    TicketScheduleCreate,
    TicketScheduleResponse,
    TicketScheduleUpdate,
    TicketSLAMilestoneResponse,
    TicketSLAResponse,
    TicketSummaryResponse,
    TicketUpdate,
)
from app.modules.users.models import User

logger = logging.getLogger(__name__)
class TicketService:

    def get_attachment(
        self,
        current_user: User,
        ticket_id: UUID,
        attachment_id: UUID,
    ) -> FileMaster:
        # Checks ticket existence and user access
        self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        attachment = TicketRepository.get_attachment_by_id(
            db=self.db,
            attachment_id=attachment_id,
            ticket_id=ticket_id,
        )

        if not attachment:
            raise AppException(
                "Attachment not found",
                status_code=404,
            )

        return attachment

    def get_attachments(
        self,
        current_user: User,
        ticket_id: UUID,
    ) -> list[FileMaster]:
        # Checks ticket existence and user access
        self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        return TicketRepository.get_attachments_by_ticket_id(
            db=self.db,
            ticket_id=ticket_id,
        )

        
        
    def upload_attachment(
        self,
        current_user: User,
        ticket_id: UUID,
        file: UploadFile,
    ) -> FileMaster:
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        if not has_permission(
            self.db, current_user, "TICKETS_UPDATE"
        ) and not has_permission(
            self.db, current_user, "TICKETS_CREATE"
        ):
            raise UnauthorizedException()

        if not file.filename:
            raise AppException(
                "File name is required",
                status_code=400,
            )

        file_name = Path(file.filename).name
        if not file_name:
            raise AppException(
                "Invalid file name",
                status_code=400,
            )

        content = file.file.read()
        if not content:
            raise AppException(
                "Uploaded file is empty",
                status_code=400,
            )

        storage_key = (
            f"tickets/{ticket.id}/"
            f"{generate_uuid()}_{file_name}"
        )

        uploaded = False

        try:
            upload_file(
                file_object=io.BytesIO(content),
                object_name=storage_key,
                content_type=file.content_type,
                file_size=len(content),
            )
            uploaded = True

            record = FileMetadataService.record_upload(
                self.db,
                parent_type=FileParentType.TICKETS,
                parent_id=ticket.id,
                purpose=FilePurpose.ATTACHMENT.value,
                file_name=file_name,
                mime_type=file.content_type,
                file_size=len(content),
                storage_path=storage_key,
                uploaded_by=current_user.id,
            )

            self.db.flush()

            self.audit_service.save_log(
                message=(
                    f"Attachment {file_name} uploaded "
                    f"to ticket {ticket.ticket_number}"
                ),
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET_ATTACHMENT",
                entity_id=record.id,
                previous_value=None,
                latest_value=json.dumps(
                    model_to_audit_dict(record),
                    default=str,
                ),
                changes=None,
            )

            self.db.commit()
            self.db.refresh(record)
            return record

        except Exception:
            self.db.rollback()

            if uploaded:
                try:
                    minio_delete(storage_key)
                except Exception:
                    logger.exception(
                        "Failed to clean up MinIO object: %s",
                        storage_key,
                    )

            raise




    def _was_ticket_reassigned_from_user(
        self,
        current_user: User,
        ticket_id: UUID,
    ) -> bool:
        from app.modules.notifications.models import Notification

        notifications = self.db.scalars(
            select(Notification).where(
                Notification.recipient_user_id == current_user.id,
                Notification.ticket_id == ticket_id,
                Notification.notification_type == "TICKET_REASSIGNED",
            )
        ).all()

        return any(
            (notification.metadata_json or {}).get("reassigned_from_you") is True
            for notification in notifications
        )





    # =========================================================
    # INITIALIZE SERVICE
    # =========================================================

    def __init__(
        self,
        db: Session,
    ):
        self.db = db
        self.repository = TicketRepository()
        self.audit_service = ApplicationLogService(db)
        

    # # =========================================================
    # # RECORD TICKET STATUS HISTORY
    # # =========================================================

    # def _record_status_history(
    #     self,
    #     ticket_id: UUID,
    #     from_status_id: UUID | None,
    #     to_status_id: UUID,
    #     changed_by: UUID,
    #     changed_at,
    # ) -> TicketHistory:
    #     history = TicketHistory(
    #         id=generate_uuid(),
    #         ticket_id=ticket_id,
    #         from_status_id=from_status_id,
    #         to_status_id=to_status_id,
    #         changed_by=changed_by,
    #         changed_at=changed_at,
    #     )

    #     self.db.add(history)
    #     self.db.flush()

    #     return history

    def _get_status_id(
        self,
        status_name: str,
    ) -> UUID:
        """
        Resolve a status name to its ticket_statuses.id.
        """

        workflow_repository = TicketWorkflowRepository()

        status_obj = (
            workflow_repository.get_status_by_name(
                db=self.db,
                name=status_name.strip().upper(),
            )
        )

        if not status_obj:
            raise AppException(
                message=(
                    f"Ticket status not found: "
                    f"{status_name}"
                ),
                status_code=500,
            )

        return status_obj.id
    
    
    @staticmethod
    def _attachment_to_response(
        file_record: FileMaster,
    ) -> TicketAttachmentResponse:
        return TicketAttachmentResponse(
            id=file_record.id,
            ticket_id=file_record.parent_id,
            file_name=file_record.file_name,
            file_type=file_record.mime_type,
            file_size=file_record.file_size,
            storage_key=file_record.storage_path,
            uploaded_by=file_record.uploaded_by,
            created_at=file_record.created_at,
            updated_at=file_record.updated_at,
            is_deleted=file_record.is_deleted,
            deleted_at=file_record.deleted_at,
        )


    # =========================================================
    # RECORD TICKET STATUS HISTORY
    # =========================================================


    def _record_status_history(
        self,
        ticket_id: UUID,
        from_status_id: UUID | None,
        to_status_id: UUID,
        changed_by: UUID,
        changed_at,
        reason: str | None = None,
    ) -> TicketHistory:
        history = TicketHistory(
            id=generate_uuid(),
            ticket_id=ticket_id,
            from_status_id=from_status_id,
            to_status_id=to_status_id,
            changed_by=changed_by,
            changed_at=changed_at,
            reason=reason,
        )

        self.db.add(history)
        self.db.flush()

        return history

    def _get_status_id(
        self,
        status_name: str,
    ) -> UUID:
        """
        Resolve a status name to its ticket_statuses.id.
        """

        workflow_repository = TicketWorkflowRepository()

        status_obj = (
            workflow_repository.get_status_by_name(
                db=self.db,
                name=status_name.strip().upper(),
            )
        )

        if not status_obj:
            raise AppException(
                message=(
                    f"Ticket status not found: "
                    f"{status_name}"
                ),
                status_code=500,
            )

        return status_obj.id

    # =========================================================
    # WORKFLOW CONFIGURATION HELPERS
    # =========================================================

    def _get_initial_status(self) -> str:
        """
        Get the initial ticket status from workflow configuration.
        """

        workflow_repository = TicketWorkflowRepository()

        statuses = workflow_repository.get_all_statuses(
            db=self.db
        )

        initial_status = next(
            (
                status
                for status in statuses
                if status.is_initial
            ),
            None,
        )

        if not initial_status:
            raise AppException(
                message="No initial ticket status is configured",
                status_code=500,
            )

        return self._normalize_workflow_status_name(
            initial_status.name
        )

    def _normalize_workflow_status_name(
        self,
        status_name: str | None,
        *,
        treat_draft_as_new: bool = False,
    ) -> str:
        """Collapse legacy ticket-status aliases into the canonical workflow name."""
        normalized = normalize_name(status_name or "")
        normalized = normalized.replace("/", "_")
        while "__" in normalized:
            normalized = normalized.replace("__", "_")

        if normalized in {"NEW", "NEW_"} or (
            normalized.startswith("NEW")
            and "UNASSIGNED" in normalized
        ):
            return "NEW"

        if treat_draft_as_new and normalized == "DRAFT":
            return "NEW"

        return normalized

    def _status_exists(
        self,
        status_name: str,
    ) -> bool:
        """
        Check whether a status exists in the workflow configuration.
        """

        workflow_repository = TicketWorkflowRepository()
        status_name = self._normalize_workflow_status_name(
            status_name
        )

        status = (
            workflow_repository.get_status_by_name(
                db=self.db,
                name=status_name,
            )
        )

        return status is not None

    def _get_transition(
        self,
        from_status: str,
        to_status: str,
    ):
        """
        Get the configured workflow transition.

        Returns:
            (
                from_status_object,
                to_status_object,
                transition
            )
        """

        workflow_repository = TicketWorkflowRepository()
        from_status = self._normalize_workflow_status_name(
            from_status,
            treat_draft_as_new=True,
        )
        to_status = self._normalize_workflow_status_name(
            to_status
        )

        from_status_obj = (
            workflow_repository.get_status_by_name(
                db=self.db,
                name=from_status,
            )
        )

        to_status_obj = (
            workflow_repository.get_status_by_name(
                db=self.db,
                name=to_status,
            )
        )

        if not from_status_obj or not to_status_obj:
            return (
                None,
                None,
                None,
            )

        transition = (
            workflow_repository.get_transition(
                db=self.db,
                from_status_id=from_status_obj.id,
                to_status_id=to_status_obj.id,
            )
        )

        return (
            from_status_obj,
            to_status_obj,
            transition,
        )

    def _get_allowed_next_statuses(
        self,
        current_status: str,
    ) -> list[str]:
        """
        Get all statuses that the current ticket
        is allowed to move to.
        """

        workflow_repository = TicketWorkflowRepository()
        current_status = self._normalize_workflow_status_name(
            current_status,
            treat_draft_as_new=True,
        )

        current_status_obj = (
            workflow_repository.get_status_by_name(
                db=self.db,
                name=current_status,
            )
        )

        if not current_status_obj:
            return []

        transitions = (
            workflow_repository.get_transitions_from_status(
                db=self.db,
                status_id=current_status_obj.id,
            )
        )

        allowed_statuses = []

        for transition in transitions:

            to_status = (
                workflow_repository.get_status(
                    db=self.db,
                    status_id=transition.to_status_id,
                )
            )

            if to_status:
                allowed_statuses.append(
                    self._normalize_workflow_status_name(
                        to_status.name
                    )
                )

        return list(dict.fromkeys(allowed_statuses))

    def _is_role_allowed_for_transition(
        self,
        current_user: User,
        transition,
    ) -> bool:
        """
        Check whether the logged-in user's role
        is allowed to perform the transition.

        Authorization comes from ticket_transition_roles.
        No role is hardcoded here.
        """

        if not transition:
            return False

        if not current_user.role_id:
            return False

        workflow_repository = TicketWorkflowRepository()

        transition_roles = (
            workflow_repository.get_transition_roles(
                db=self.db,
                transition_id=transition.id,
            )
        )

        return any(
            transition_role.role_id
            == current_user.role_id
            for transition_role in transition_roles
        )

    
    def _validate_status_transition(
        self,
        current_status: str,
        new_status: str,
        current_user: User,
        allow_unassign: bool = False,
    ) -> None:
        """
        Validate ticket status transitions.

        The allow_unassign flag permits the dedicated unassignment
        operation to transition to NEW without requiring
        a configured workflow transition or transition-role mapping.

        All other operations continue to use normal workflow validation.
        """

        current_status = self._normalize_workflow_status_name(
            current_status,
            treat_draft_as_new=True,
        )
        new_status = self._normalize_workflow_status_name(
            new_status
        )
        if current_status in {
            "ON_HOLD_PENDING",
            "CANCELLED_PENDING",
        }:
            raise AppException(
                message=(
                    "This ticket has a pending exception request. "
                    "Complete or withdraw that request before changing "
                    "the normal ticket workflow."
                ),
                status_code=409,
            )

        if new_status in {
            "ON_HOLD_PENDING",
            "CANCELLED_PENDING",
        }:
            raise AppException(
                message=(
                    "Pending exception statuses can only be set through the "
                    "Admin exception workflow."
                ),
                status_code=403,
            )

        # Preserve existing exception-state restrictions.
        if current_status == "CANCELLED":
            raise AppException(
                message="Cancelled tickets cannot be changed.",
                status_code=409,
            )

        if current_status == "ON_HOLD":
            raise AppException(
                message=(
                    "On-hold tickets must be resumed "
                    "using the dedicated resume operation."
                ),
                status_code=409,
            )

        if new_status in {"ON_HOLD", "CANCELLED"}:
            raise AppException(
                message=(
                    "Use the dedicated exception operation "
                    "to hold or cancel a ticket."
                ),
                status_code=409,
            )

        
        if not self._status_exists(new_status):
            raise AppException(
                message=f"Invalid ticket status: {new_status}",
                status_code=400,
            )

        
        if allow_unassign and new_status == "NEW":
            if current_status == new_status:
                raise AppException(
                    message=f"Ticket is already in status {current_status}",
                    status_code=400,
                )
            return

        # Preserve existing same-status validation.
        if current_status == new_status:
            raise AppException(
                message=f"Ticket is already in status {current_status}",
                status_code=400,
            )

        # Preserve configured workflow transition validation.
        (
            _,
            _,
            transition,
        ) = self._get_transition(
            from_status=current_status,
            to_status=new_status,
        )

        if not transition:
            allowed_statuses = self._get_allowed_next_statuses(
                current_status=current_status
            )

            if allowed_statuses:
                allowed = ", ".join(allowed_statuses)
                raise AppException(
                    message=(
                        f"Invalid status transition: "
                        f"{current_status} -> {new_status}. "
                        f"Allowed next statuses: {allowed}"
                    ),
                    status_code=400,
                )

            raise AppException(
                message=(
                    "No status transition is configured "
                    f"from {current_status}"
                ),
                status_code=400,
            )

        # Preserve existing role validation.
        if not self._is_role_allowed_for_transition(
            current_user=current_user,
            transition=transition,
        ):
            raise UnauthorizedException()

    # =========================================================
    # GET TICKET SUMMARY
    # =========================================================

    def get_ticket_summary(
        self,
        current_user: User,
    ) -> TicketSummaryResponse:

        summary_rows = (
            TicketRepository.get_ticket_summary(
                db=self.db
            )
        )

        total_tickets = 0
        completed_tickets = 0
        clients = []

        for row in summary_rows:

            client_repository = ClientRepository(
                self.db
            )

            client = client_repository.get_by_id(
                row.client_id
            )

            if not client:
                continue

            client_total = (
                row.total_tickets or 0
            )

            client_completed = (
                row.completed_tickets or 0
            )

            client_remaining = (
                client_total - client_completed
            )

            total_tickets += client_total
            completed_tickets += client_completed

            clients.append(
                ClientTicketSummary(
                    client_id=client.id,
                    client_name=client.name,
                    total_tickets=client_total,
                    completed_tickets=client_completed,
                    remaining_tickets=client_remaining,
                )
            )

        return TicketSummaryResponse(
            total_tickets=total_tickets,
            completed_tickets=completed_tickets,
            remaining_tickets=(
                total_tickets - completed_tickets
            ),
            clients=clients,
        )

    # =========================================================
    # CONVERT MODEL -> RESPONSE
    # =========================================================

    def _to_response(
        self,
        ticket: Ticket,
    ) -> TicketResponse:

        # ── asset ids + names ──────────────────────────────
        asset_ids = TicketRepository.get_asset_ids(
            db=self.db,
            ticket_id=ticket.id,
        )

        asset_objects = [
            AssetRepository(self.db).get_by_id(aid)
            for aid in asset_ids
        ]

        assets = [
            AssetInfo(id=a.id, name=a.name)
            for a in asset_objects
            if a is not None
        ]

        # ── customer name ──────────────────────────────────
        customer = (
            self.db.query(User)
            .filter(User.id == ticket.customer_user_id)
            .first()
        )
        customer_user_name = customer.name if customer else None

        # ── client name ────────────────────────────────────
        client = ClientRepository(self.db).get_by_id(ticket.client_id)
        client_name = client.name if client else None

        # ── site name ──────────────────────────────────────
        site = SiteRepository(self.db).get_by_id(ticket.site_id)
        site_name = site.name if site else None

        # ── assigned engineer name ─────────────────────────
        assigned_site_engineer_name = None
        if ticket.assigned_site_engineer_id:
            engineer = (
                self.db.query(User)
                .filter(User.id == ticket.assigned_site_engineer_id)
                .first()
            )
            assigned_site_engineer_name = engineer.name if engineer else None

        camera_profile_name = None
        camera_resolution = None
        camera_default_emissivity = None
        if ticket.camera_profile_id:
            from app.modules.configuration.models import ThermalCameraProfile

            camera = self.db.get(ThermalCameraProfile, ticket.camera_profile_id)
            if camera is not None:
                camera_profile_name = f"{camera.manufacturer} - {camera.model}"
                camera_resolution = (
                    f"{camera.resolution_width} x {camera.resolution_height}"
                )
                camera_default_emissivity = camera.default_emissivity

        # ── attachments ────────────────────────────────────
        raw_attachments = TicketRepository.get_attachments_by_ticket_id(
            db=self.db,
            ticket_id=ticket.id,
        )

        attachments = [
            self._attachment_to_response(record)
            for record in raw_attachments
        ]

        return TicketResponse(
            id=ticket.id,
            ticket_number=ticket.ticket_number,
            customer_user_id=ticket.customer_user_id,
            customer_user_name=customer_user_name,
            client_id=ticket.client_id,
            client_name=client_name,
            site_id=ticket.site_id,
            site_name=site_name,
            title=ticket.title,
            scope_note=ticket.scope_note,
            priority=ticket.priority,
            due_date=ticket.due_date,
            application_types=ticket.application_types,
            camera_profile_id=ticket.camera_profile_id,
            camera_profile_name=camera_profile_name,
            camera_resolution=camera_resolution,
            camera_default_emissivity=camera_default_emissivity,
            assets=assets,
            assigned_site_engineer_id=ticket.assigned_site_engineer_id,
            assigned_site_engineer_name=assigned_site_engineer_name,
            status=ticket.status,
            attachments=attachments,
            created_at=ticket.created_at,
            updated_at=ticket.updated_at,
            is_deleted=ticket.is_deleted,
            deleted_at=ticket.deleted_at,
            **self._report_lifecycle_fields(ticket),
        )

    def _report_lifecycle_fields(self, ticket: Ticket) -> dict:
        """Share / acknowledgement / re-visit info for TicketResponse."""
        # Lazy: report_lifecycle_service imports this module, so a top-level
        # import is circular.
        from app.modules.tickets.report_lifecycle_service import REPORT_SHARED_STATUSES

        ack = TicketRepository.get_acknowledgement(self.db, ticket.id)
        shared = (ticket.status or "").strip().upper() in REPORT_SHARED_STATUSES
        return {
            "report_shared_at": ticket.report_delivered_at if shared or ack else None,
            "acknowledged_by_id": ack.acknowledged_by if ack else None,
            "acknowledged_by_name": ack.user_name if ack else None,
            "acknowledged_by_email": ack.user_email if ack else None,
            "acknowledged_at": (
                to_timezone(ack.acknowledged_at, "UTC") if ack else None
            ),
            "revisit_required": revisit_pending(self.db, ticket),
        }

    # =========================================================
    # REPT-07: STATUSES OWNED BY DEDICATED ACTIONS (C2)
    # =========================================================

    _REVIEW_OWNED_STATUSES = {"APPROVED", "REJECTED"}
    _SHARE_OWNED_STATUSES = {
        "REPORT_SHARED",
        "AWAITING_CUSTOMER_ACKNOWLEDGEMENT",
    }
    _ACK_GUARDED_FROM = {
        "APPROVED",
        "REPORT_SHARED",
        "AWAITING_CUSTOMER_ACKNOWLEDGEMENT",
    }

    def _guard_report_lifecycle_change(
        self,
        ticket: Ticket,
        target_status: str,
    ) -> None:
        """
        Change status must not skip the report lifecycle actions:
          - APPROVED / REJECTED      -> Review Workbench (approve / reject)
          - REPORT_SHARED / AWAITING -> Share report (Reports page)
          - CLOSED after approval    -> customer acknowledgement
          - SITE_VISITED while a re-visit is pending -> reschedule first
        """
        from app.modules.tickets.revisit_service import (
            REVISIT_REQUIRED_MESSAGE,
            revisit_pending,
        )

        current = (ticket.status or "").strip().upper()
        target = (target_status or "").strip().upper()

        if target in self._REVIEW_OWNED_STATUSES:
            raise AppException(
                message=(
                    "Approve or reject the report in the Review Workbench; "
                    "the ticket status follows the review."
                ),
                status_code=409,
            )

        if target in self._SHARE_OWNED_STATUSES:
            raise AppException(
                message=(
                    "Use Share report on the Reports page to share an "
                    "approved report with the customer."
                ),
                status_code=409,
            )

        if target == "CLOSED" and current in self._ACK_GUARDED_FROM:
            raise AppException(
                message=(
                    "This ticket is closed when the customer acknowledges "
                    "the shared report."
                ),
                status_code=409,
            )

        if (
            current == "SITE_VISIT_SCHEDULED"
            and target == "SITE_VISITED"
            and revisit_pending(self.db, ticket)
        ):
            raise AppException(
                message=REVISIT_REQUIRED_MESSAGE,
                status_code=409,
            )

    # =========================================================
    # STEP WORK CHECK (Change status dropdown only)
    # =========================================================

    def _ensure_step_work_done(
        self,
        ticket: Ticket,
        target_status: str,
    ) -> None:
        """
        Block a manual status change until the real work for that step
        is done. Automatic moves (schedule, image upload, analysis,
        report submit) do not come through here.
        """
        from app.modules.inspections.models import Inspection

        target = self._normalize_workflow_status_name(target_status)

        if target not in {
            "SITE_VISIT_SCHEDULED",
            "SITE_VISITED",
            "IMAGES_UPLOADED",
            "ANALYSIS_COMPLETE",
            "REPORT_DRAFTED",
            "PENDING_ADMIN_REVIEW",
        }:
            return

        def _fail(message: str) -> None:
            raise AppException(message=message, status_code=409)

        # ---- Schedule (Site Visit Scheduled / Site Visited) ----
        if target in {"SITE_VISIT_SCHEDULED", "SITE_VISITED"}:
            schedule = TicketRepository.get_schedule_by_ticket_id(
                self.db,
                ticket.id,
            )
            if schedule is None:
                _fail(
                    "The site engineer has not scheduled the site visit yet."
                    if target == "SITE_VISIT_SCHEDULED"
                    else "Site visit has not been scheduled yet."
                )
            return

        inspections = self.db.scalars(
            select(Inspection).where(
                Inspection.ticket_id == ticket.id,
                Inspection.is_deleted.is_(False),
            )
        ).all()
        inspection_ids = [inspection.id for inspection in inspections]

        # ---- Images (Images Uploaded / Analysis Complete) ----
        if target in {"IMAGES_UPLOADED", "ANALYSIS_COMPLETE"}:
            has_images = bool(inspection_ids) and self.db.scalar(
                select(FileMaster.id)
                .where(
                    FileMaster.parent_type == FileParentType.INSPECTIONS.value,
                    FileMaster.parent_id.in_(inspection_ids),
                    FileMaster.purpose == FilePurpose.INSPECTION_IMAGE.value,
                    FileMaster.is_deleted.is_(False),
                )
                .limit(1)
            ) is not None

            if not has_images:
                _fail("The site engineer has not uploaded any images yet.")

            if target == "ANALYSIS_COMPLETE" and not any(
                (inspection.report_details or {}).get("auto_drafted_at")
                for inspection in inspections
            ):
                _fail("Image analysis has not been done yet.")
            return

        # ---- Report (Report Drafted / Pending Admin Review) ----
        inspection_statuses = {
            (inspection.status or "").strip().upper()
            for inspection in inspections
        }

        if target == "REPORT_DRAFTED" and not (
            inspection_statuses
            & {"DRAFT", "PENDING_ADMIN_REVIEW", "APPROVED"}
        ):
            _fail("No report has been drafted yet.")

        if (
            target == "PENDING_ADMIN_REVIEW"
            and "PENDING_ADMIN_REVIEW" not in inspection_statuses
        ):
            _fail("The report has not been submitted for review yet.")

    # =========================================================
    # VALIDATE CLIENT + SITE
    # =========================================================

    def _resolve_location(
        self,
        current_user: User,
        client_id: UUID,
        site_id: UUID,
    ):

        client = ClientRepository(
            self.db
        ).get_by_id(client_id)

        if not client:
            raise AppException(
                message="Client not found",
                status_code=404,
            )

        if (
            current_user.client_id is not None
            and current_user.client_id != client.id
        ):
            raise AppException(
                message=(
                    "You are not allowed to raise "
                    "a ticket for this client"
                ),
                status_code=403,
            )

        site = SiteRepository(
            self.db
        ).get_by_id(site_id)

        if not site:
            raise AppException(
                message="Site not found",
                status_code=404,
            )

        if site.client_id != client.id:
            raise AppException(
                message=(
                    "Site not found for the "
                    "selected client"
                ),
                status_code=404,
            )

        return client, site

    # =========================================================
    # VALIDATE ASSETS
    # =========================================================

    def _validate_assets(
        self,
        site_id: UUID,
        asset_ids: list[UUID],
    ):

        if not asset_ids:
            raise AppException(
                message="At least one asset is required",
                status_code=400,
            )

        unique_asset_ids = list(
            dict.fromkeys(asset_ids)
        )

        for asset_id in unique_asset_ids:

            asset = AssetRepository(
                self.db
            ).get_by_id(asset_id)

            if not asset:
                raise AppException(
                    message=(
                        f"Asset not found: "
                        f"{asset_id}"
                    ),
                    status_code=404,
                )

            if asset.site_id != site_id:
                raise AppException(
                    message=(
                        f"Asset {asset_id} does not "
                        "belong to the selected site"
                    ),
                    status_code=400,
                )

        return unique_asset_ids

    # =========================================================
    # GENERATE SCHEDULE NUMBER
    # =========================================================

    def _generate_schedule_number(self) -> str:
        last_schedule = TicketRepository.get_latest_schedule(self.db)

        if not last_schedule or not last_schedule.schedule_number:
            next_number = 1
        else:
            try:
                last_number = int(
                    last_schedule.schedule_number.replace("SCH", "")
                )
                next_number = last_number + 1
            except (ValueError, AttributeError):
                next_number = 1

        return f"SCH{next_number:06d}"

    # =========================================================
    # GENERATE TICKET NUMBER
    # =========================================================

    def _generate_ticket_number(self) -> str:
        max_number = (
            self.db.query(
                func.max(
                    cast(
                        func.substring(Ticket.ticket_number, 5),
                        Integer
                    )
                )
            )
            .filter(
                Ticket.ticket_number.op("REGEXP")(
                    r"^TKT-[0-9]+$"
                )
            )
            .scalar()
        )

        next_number = (max_number or 0) + 1

        return f"TKT-{next_number:05d}"

    def _caller_is_admin(self, current_user: User) -> bool:
        role = RoleRepository(self.db).get_by_id(current_user.role_id)
        role_name = normalize_name(role.name) if role and not role.is_deleted else ""
        return role_name in {"ADMIN", "ADMINISTRATOR"}

    def _approved_camera_profile(self, camera_profile_id: UUID | None):
        if camera_profile_id is None:
            return None
        from app.modules.configuration.models import ThermalCameraProfile

        profile = self.db.get(ThermalCameraProfile, camera_profile_id)
        if profile is None or not profile.is_active or not profile.is_approved:
            raise AppException(
                "Select an approved, active camera profile.",
                status_code=422,
            )
        return profile

    def list_approved_camera_profiles(
        self, current_user: User
    ) -> list[TicketCameraOption]:
        role = RoleRepository(self.db).get_by_id(current_user.role_id)
        role_name = normalize_name(role.name) if role and not role.is_deleted else ""
        is_admin = role_name in {"ADMIN", "ADMINISTRATOR"}
        if not (
            is_admin
            or has_permission(self.db, current_user, "TICKETS_ASSIGN")
            or has_permission(self.db, current_user, "TICKETS_CREATE")
            or has_permission(self.db, current_user, "TICKETS_UPDATE")
            or can_view_all(self.db, current_user, "tickets")
        ):
            raise UnauthorizedException()

        from app.modules.configuration.models import ThermalCameraProfile

        rows = (
            self.db.query(ThermalCameraProfile)
            .filter(
                ThermalCameraProfile.is_active.is_(True),
                ThermalCameraProfile.is_approved.is_(True),
            )
            .order_by(
                ThermalCameraProfile.manufacturer,
                ThermalCameraProfile.model,
            )
            .all()
        )
        return [
            TicketCameraOption(
                id=row.id,
                manufacturer=row.manufacturer,
                model=row.model,
                resolution_width=row.resolution_width,
                resolution_height=row.resolution_height,
                default_emissivity=row.default_emissivity,
                display_name=f"{row.manufacturer} - {row.model}",
                is_default=bool(row.is_default),
            )
            for row in rows
        ]

    # =========================================================
    # CREATE TICKET
    # =========================================================

    def create_ticket(
        self,
        current_user: User,
        data: TicketCreate,
        files: list[UploadFile] | None = None,
    ) -> TicketResponse:

        if not has_permission(
            self.db, current_user, "TICKETS_CREATE",
        ):
            raise UnauthorizedException()

        logger.info(
            "Creating ticket | customer_user_id=%s | client_id=%s | site_id=%s",
            current_user.id, data.client_id, data.site_id,
        )

        client, site = self._resolve_location(
            current_user=current_user,
            client_id=data.client_id,
            site_id=data.site_id,
        )

        asset_ids = self._validate_assets(
            site_id=site.id,
            asset_ids=data.asset_ids,
        )
        self._approved_camera_profile(data.camera_profile_id)

        initial_status = self._get_initial_status()

        ticket_id = generate_uuid()
        ticket_number = self._generate_ticket_number()

        now = now_in_timezone(current_user.timezone)

        ticket = Ticket(
            id=ticket_id,
            ticket_number=ticket_number,
            customer_user_id=current_user.id,
            client_id=client.id,
            site_id=site.id,
            title=data.title,
            scope_note=data.scope_note,
            priority=data.priority,
            due_date=data.due_date,
            application_types=data.application_types,
            camera_profile_id=data.camera_profile_id,
            assigned_site_engineer_id=None,
            status=initial_status,
            created_at=utc_now(),
            updated_at=None,
            is_deleted=False,
            deleted_at=None,
        )

        # track MinIO keys so we can clean up on failure
        uploaded_storage_keys: list[str] = []

        try:
            # ---- STAGE TICKET ----
            ticket = TicketRepository.create(
                db=self.db,
                ticket=ticket,
            )

            # ---- STAGE ASSET MAPPINGS ----
            for asset_id in asset_ids:
                TicketRepository.create_ticket_asset(
                    db=self.db,
                    ticket_id=ticket.id,
                    asset_id=asset_id,
                )


            for file in (files or []):
                if not file or not file.filename:
                    continue

                file_content = file.file.read()

                if not file_content:
                    continue

                file_size = len(file_content)
                attachment_id = generate_uuid()
                file_name = Path(file.filename).name

                storage_key = (
                    f"tickets/{ticket.id}/"
                    f"{attachment_id}_{file_name}"
                )

                # Upload to MinIO using a fresh BytesIO so the
                # seek(0) inside upload_file works on our copy.
                upload_file(
                    file_object=io.BytesIO(file_content),
                    object_name=storage_key,
                    content_type=file.content_type,
                    file_size=file_size,
                )
                uploaded_storage_keys.append(storage_key)
                record = FileMetadataService.record_upload(
                    self.db,
                    parent_type=FileParentType.TICKETS,
                    parent_id=ticket.id,
                    purpose=FilePurpose.ATTACHMENT.value,
                    file_name=file.filename,
                    mime_type=file.content_type,
                    file_size=file_size,
                    storage_path=storage_key,
                    uploaded_by=current_user.id,
                )
                self.db.flush()


                self.audit_service.save_log(
                    message=(
                        f"Attachment {file.filename} uploaded "
                        f"during creation of ticket "
                        f"{ticket.ticket_number}"
                    ),
                    user_name=current_user.email,
                    operation=OperationType.CREATE,
                    module="TICKET_MANAGEMENT",
                    entity_type="TICKET_ATTACHMENT",
                    entity_id=record.id,
                    previous_value=None,
                    latest_value=json.dumps(
                        model_to_audit_dict(record),
                        default=str,
                    ),
                    changes=None,
                )

            # ---- STAGE AUDIT LOG (ticket) ----
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} "
                    f"created successfully"
                ),
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=None,
                latest_value=json.dumps(
                    model_to_audit_dict(ticket),
                    default=str,
                ),
                changes=None,
            )

            # ---- SINGLE COMMIT ----
            self.db.commit()
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()
            logger.exception(
                "Failed to create ticket | user_id=%s",
                current_user.id,
            )
            # Best-effort: remove any MinIO objects already
            # uploaded so we don't leave orphaned files.
            for key in uploaded_storage_keys:
                try:
                    minio_delete(key)
                except Exception:
                    logger.warning(
                        "Could not clean up MinIO object | key=%s", key
                    )
            raise

        logger.info(
            "Ticket created successfully | ticket_id=%s | number=%s",
            ticket.id, ticket.ticket_number,
        )
        return self._to_response(ticket)

    # =========================================================
    # GET ALL TICKETS
    # =========================================================

    def get_tickets(
        self,
        current_user: User,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        client_id: UUID | None = None,
        status: str | None = None,
    ) -> dict:

        logger.info(
            "get_tickets | user_id=%s | role_id=%s",
            current_user.id, current_user.role_id,
        )

        perms = assigned_permissions(self.db, current_user)
        logger.info("get_tickets | permissions=%s", perms)

        if can_view_all(
            self.db,
            current_user,
            "tickets",
        ):
            logger.info("get_tickets | branch=all")
            customer_user_id = None
            site_engineer_id = None

        elif has_permission(
            self.db,
            current_user,
            "TICKETS_STATUS",
        ) or has_permission(
            self.db,
            current_user,
            "TICKETS_ACCEPT",
        ):
            logger.info(
                "get_tickets | branch=site_engineer | user_id=%s",
                current_user.id,
            )
            customer_user_id = None
            site_engineer_id = current_user.id

        else:
            logger.info("get_tickets | branch=customer")
            customer_user_id = current_user.id
            site_engineer_id = None

        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 100))
        offset = (page - 1) * page_size
        normalized_status = (status or "").strip() or None
        normalized_search = (search or "").strip() or None

        accessible_scopes = {
            (cid, sid)
            for cid in allowed_client_ids(self.db, current_user)
            for sid in allowed_site_ids(self.db, current_user, cid)
        }

        tickets, total = TicketRepository.list_paginated(
            db=self.db,
            customer_user_id=customer_user_id,
            site_engineer_id=site_engineer_id,
            client_id=client_id,
            status=normalized_status,
            search=normalized_search,
            offset=offset,
            limit=page_size,
            accessible_scopes=accessible_scopes,
        )

        logger.info(
            "get_tickets | returned=%d | total=%d | page=%d | page_size=%d",
            len(tickets), total, page, page_size,
        )

        total_pages = max(1, (total + page_size - 1) // page_size) if total else 0
        return {
            "items": [self._to_response(ticket) for ticket in tickets],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    # =========================================================
    # GET MY TICKETS  (site engineer — their assigned tickets)
    # =========================================================

    def get_my_tickets(
        self,
        current_user: User,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        client_id: UUID | None = None,
        status: str | None = None,
    ) -> dict:
        """
        Returns all tickets where assigned_site_engineer_id
        equals the current user's id.

        Used by the dedicated GET /api/tickets/my-tickets
        endpoint so the frontend never has to rely on
        permission-based branching in get_tickets().
        """

        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 100))
        offset = (page - 1) * page_size
        normalized_status = (status or "").strip() or None
        normalized_search = (search or "").strip() or None

        # Clients and sites of the tickets assigned to this engineer.
        accessible_scopes = {
            (row.client_id, row.site_id)
            for row in self.db.execute(
                select(Ticket.client_id, Ticket.site_id)
                .where(
                    Ticket.assigned_site_engineer_id == current_user.id,
                    Ticket.is_deleted.is_(False),
                )
                .distinct()
            )
        }

        tickets, total = TicketRepository.list_paginated(
            db=self.db,
            site_engineer_id=current_user.id,
            client_id=client_id,
            status=normalized_status,
            search=normalized_search,
            offset=offset,
            limit=page_size,
            accessible_scopes=accessible_scopes,
        )

        logger.info(
            "get_my_tickets | user_id=%s | returned=%d | total=%d | page=%d "
            "| page_size=%d",
            current_user.id,
            len(tickets),
            total,
            page,
            page_size,
        )

        total_pages = max(1, (total + page_size - 1) // page_size) if total else 0
        return {
            "items": [self._to_response(ticket) for ticket in tickets],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    # =========================================================
    # SEARCH TICKETS
    # =========================================================

    def search_tickets(
        self,
        current_user: User,
        search: str,
    ) -> list[TicketResponse]:

        customer_user_id = None
        site_engineer_id = None

        if not can_view_all(
            self.db,
            current_user,
            "tickets",
        ):

            if has_permission(
                self.db,
                current_user,
                "TICKETS_STATUS",
            ) or has_permission(
                self.db,
                current_user,
                "TICKETS_ACCEPT",
            ):

                site_engineer_id = (
                    current_user.id
                )

            else:

                customer_user_id = (
                    current_user.id
                )

        tickets = TicketRepository.search(
            db=self.db,
            search=search.strip(),
            customer_user_id=customer_user_id,
            site_engineer_id=site_engineer_id,
        )

        return [
            self._to_response(ticket)
            for ticket in tickets
        ]

    # =========================================================
    # GET SINGLE TICKET
    # =========================================================

    def get_ticket(
        self,
        current_user: User,
        ticket_id: UUID,
        *,
        for_update: bool = False,
    ) -> Ticket:

        fetch_ticket = (
            TicketRepository.get_by_id_for_update
            if for_update
            else TicketRepository.get_by_id
        )
        ticket = fetch_ticket(db=self.db, ticket_id=ticket_id)

        if not ticket:
            raise AppException(
                message="Ticket not found",
                status_code=404,
            )

        if can_view_all(
            self.db,
            current_user,
            "tickets",
        ):
            return ticket

        if ticket.customer_user_id == current_user.id:
            return ticket

        if (
            ticket.assigned_site_engineer_id
            == current_user.id
        ):
            return ticket

        raise AppException(
            message="Ticket not found",
            status_code=404,
        )

    # =========================================================
    # DELETE TICKET  (soft-delete ticket + attachments,
    #                 hard-delete assets/schedule/history)
    # =========================================================

    def delete_ticket(
        self,
        current_user: User,
        ticket_id: UUID,
    ) -> None:

        if not has_permission(
            self.db, current_user, "TICKETS_DELETE",
        ):
            raise UnauthorizedException()

        ticket = TicketRepository.get_by_id(
            db=self.db,
            ticket_id=ticket_id,
        )
        if not ticket:
            raise AppException(
                message="Ticket not found",
                status_code=404,
            )

        now = now_in_timezone(current_user.timezone)

        previous_value = json.dumps(
            model_to_audit_dict(ticket),
            default=str,
        )

        # Keys collected here so we can clean MinIO after commit
        storage_keys: list[str] = []

        try:
            # 1. Soft-delete attachments, collect MinIO keys
            storage_keys = TicketRepository.soft_delete_all_attachments(
                db=self.db,
                ticket_id=ticket_id,
                deleted_at=now,
            )

            # 2. Soft-delete ticket_assets / schedule / history
            TicketRepository.soft_delete_related(
                db=self.db,
                ticket_id=ticket_id,
                deleted_at=now,
            )

            # 3. Soft-delete the ticket itself
            TicketRepository.soft_delete_ticket(
                db=self.db,
                ticket=ticket,
                deleted_at=now,
            )

            # 4. Audit log
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} "
                    f"deleted by {current_user.email}"
                ),
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            # 5. Single commit
            self.db.commit()

        except Exception:
            self.db.rollback()
            logger.exception(
                "Failed to delete ticket | ticket_id=%s",
                ticket_id,
            )
            raise

        # 6. Best-effort MinIO cleanup AFTER commit
        #    (attachments are already soft-deleted in DB)
        for key in storage_keys:
            try:
                minio_delete(key)
            except Exception:
                logger.warning(
                    "Could not delete MinIO object after ticket delete | key=%s",
                    key,
                )

        logger.info(
            "Ticket deleted | ticket_id=%s | number=%s",
            ticket_id, ticket.ticket_number,
        )

    # =========================================================
    # GET TICKET HISTORY
    # =========================================================

    def get_ticket_history(
        self,
        current_user: User,
        ticket_id: UUID,
    ):
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        # Alias from_status and to_status so both can be joined independently
        FromStatusAlias = aliased(TicketStatus, flat=True)
        ToStatusAlias   = aliased(TicketStatus, flat=True)

        statement = (
            select(
                TicketHistory.id,
                TicketHistory.ticket_id,
                TicketHistory.from_status_id,
                TicketHistory.to_status_id,
                TicketHistory.changed_by,
                TicketHistory.changed_at,
                TicketHistory.reason,
                User.first_name,
                User.last_name,
                FromStatusAlias.name.label("from_status_name"),
                ToStatusAlias.name.label("to_status_name"),
            )
            .join(
                User,
                User.id == TicketHistory.changed_by,
            )
            .outerjoin(
                FromStatusAlias,
                FromStatusAlias.id == TicketHistory.from_status_id,
            )
            .join(
                ToStatusAlias,
                ToStatusAlias.id == TicketHistory.to_status_id,
            )
            .where(
                TicketHistory.ticket_id == ticket.id,
            )
            .order_by(
                TicketHistory.changed_at.asc(),
            )
        )

        rows = self.db.execute(statement).all()

        return [
            {
                "id": row.id,
                "ticket_id": row.ticket_id,
                "ticket_number": ticket.ticket_number,
                "ticket_title": ticket.title,
                "from_status_id": row.from_status_id,
                "from_status_name": row.from_status_name,
                "to_status_id": row.to_status_id,
                "to_status_name": row.to_status_name,
                "changed_by": row.changed_by,
                "changed_by_name": (
                    f"{row.first_name} {row.last_name}"
                ).strip(),
                "changed_at": row.changed_at,
                "reason": row.reason,
            }
            for row in rows
        ]

    # =========================================================
    # ST-056 - TICKET REASSIGNMENTS (who, from, to, why, when)
    # =========================================================
    def get_ticket_reassignments(
        self,
        current_user: User,
        ticket_id: UUID,
    ):
        # Same access rules as ticket history.
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        records = self.db.scalars(
            select(TicketReassignment)
            .where(TicketReassignment.ticket_id == ticket.id)
            .order_by(TicketReassignment.reassigned_at.asc())
        ).all()

        user_ids = {
            user_id
            for record in records
            for user_id in (
                record.from_assignee_id,
                record.to_assignee_id,
                record.reassigned_by,
            )
            if user_id is not None
        }

        users = (
            {
                user.id: user
                for user in self.db.scalars(
                    select(User).where(User.id.in_(user_ids))
                ).all()
            }
            if user_ids
            else {}
        )

        def _name(user_id: UUID | None) -> str | None:
            user = users.get(user_id) if user_id else None
            if user is None:
                return None
            return (
                f"{user.first_name or ''} {user.last_name or ''}"
            ).strip() or user.email

        return [
            {
                "id": record.id,
                "ticket_id": record.ticket_id,
                "history_id": record.history_id,
                "from_assignee_id": record.from_assignee_id,
                "from_assignee_name": _name(record.from_assignee_id),
                "to_assignee_id": record.to_assignee_id,
                "to_assignee_name": _name(record.to_assignee_id),
                "reason": record.reason,
                "reassigned_by": record.reassigned_by,
                "reassigned_by_name": _name(record.reassigned_by),
                "reassigned_at": record.reassigned_at,
            }
            for record in records
        ]

    # =========================================================
    # UPDATE TICKET
    # =========================================================
    def update_ticket(
        self,
        current_user: User,
        ticket_id: UUID,
        data: TicketUpdate,
    ) -> TicketResponse:

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        if not (
            can_view_all(self.db, current_user, "tickets")
            or has_permission(self.db, current_user, "TICKETS_UPDATE")
            or (
                has_permission(self.db, current_user, "TICKETS_CREATE")
                and ticket.customer_user_id == current_user.id
            )
        ):
            raise UnauthorizedException()

        logger.info(
            "Updating ticket | ticket_id=%s | user_id=%s",
            ticket_id, current_user.id,
        )

        previous_value = json.dumps(
            model_to_audit_dict(ticket),
            default=str,
        )

        try:
            # ---- LOCATION UPDATE ----
            if data.client_id is not None or data.site_id is not None:
                client_id = (
                    data.client_id
                    if data.client_id is not None
                    else ticket.client_id
                )
                site_id = (
                    data.site_id
                    if data.site_id is not None
                    else ticket.site_id
                )
                client, site = self._resolve_location(
                    current_user=current_user,
                    client_id=client_id,
                    site_id=site_id,
                )
                ticket.client_id = client.id
                ticket.site_id = site.id

            # ---- SCALAR FIELDS ----
            if data.title is not None:
                ticket.title = data.title
            if data.scope_note is not None:
                ticket.scope_note = data.scope_note
            if data.priority is not None:
                ticket.priority = data.priority
            if data.due_date is not None:
                ticket.due_date = data.due_date
            if data.application_types is not None:
                ticket.application_types = data.application_types
            if "camera_profile_id" in data.model_fields_set:
                self._approved_camera_profile(data.camera_profile_id)
                ticket.camera_profile_id = data.camera_profile_id

            ticket.updated_at = now_in_timezone(current_user.timezone)

            # ---- STAGE TICKET UPDATE ----
            ticket = TicketRepository.update(db=self.db, ticket=ticket)

            # ---- STAGE ASSET CHANGES ----
            if data.asset_ids is not None:
                asset_ids = self._validate_assets(
                    site_id=ticket.site_id,
                    asset_ids=data.asset_ids,
                )
                TicketRepository.delete_ticket_assets(
                    db=self.db, ticket_id=ticket.id,
                )
                for asset_id in asset_ids:
                    TicketRepository.create_ticket_asset(
                        db=self.db,
                        ticket_id=ticket.id,
                        asset_id=asset_id,
                    )

            # ---- CAPTURE LATEST + CHANGES ----
            latest_value = json.dumps(
                model_to_audit_dict(ticket),
                default=str,
            )

            changes = calculate_changes(
                previous_value,
                latest_value,
            )

            # ---- STAGE AUDIT LOG ----
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} "
                    f"updated successfully"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,      # ✅ dict — save_log serializes
            )

            # ---- SINGLE COMMIT ----
            self.db.commit()
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()
            logger.exception(
                "Failed to update ticket | ticket_id=%s",
                ticket_id,
            )
            raise

        return self._to_response(ticket)

    def assign_camera(
        self,
        current_user: User,
        ticket_id: UUID,
        camera_profile_id: UUID,
    ) -> TicketResponse:
        """Save the camera for a scheduled visit without changing the status."""
        role = RoleRepository(self.db).get_by_id(current_user.role_id)
        role_name = normalize_name(role.name) if role and not role.is_deleted else ""
        is_admin = role_name in {"ADMIN", "ADMINISTRATOR"}
        if not is_admin and not has_permission(
            self.db, current_user, "TICKETS_ASSIGN"
        ):
            raise UnauthorizedException()

        ticket = self.get_ticket(
            current_user=current_user, ticket_id=ticket_id, for_update=True
        )
        current_status = (ticket.status or "").strip().upper()
        if current_status != "SITE_VISIT_SCHEDULED":
            raise AppException(
                "Assign the camera after the site visit is scheduled. "
                "The status stays Site Visit Scheduled.",
                status_code=400,
            )

        profile = self._approved_camera_profile(camera_profile_id)
        if profile is None:
            raise AppException(
                "Select an approved, active camera profile.",
                status_code=422,
            )
        now = now_in_timezone(current_user.timezone)
        status_id = self._get_status_id(ticket.status)
        camera_name = f"{profile.manufacturer} - {profile.model}"
        reason = (
            f"Camera assigned: {camera_name} "
            f"({profile.resolution_width} x {profile.resolution_height}), "
            f"emissivity {profile.default_emissivity}. "
            "Status stays Site Visit Scheduled. "
            "Next: the site engineer completes the visit, then the status "
            "changes to Site Visited and image upload opens."
        )

        camera_changed = ticket.camera_profile_id != profile.id
        try:
            ticket.camera_profile_id = profile.id
            ticket.updated_at = now
            TicketRepository.update(db=self.db, ticket=ticket)
            self._record_status_history(
                ticket_id=ticket.id,
                from_status_id=status_id,
                to_status_id=status_id,
                changed_by=current_user.id,
                changed_at=now,
                reason=reason,
            )
            if camera_changed and ticket.assigned_site_engineer_id is not None:
                NotificationService.create_in_transaction(
                    db=self.db,
                    recipient_user_id=ticket.assigned_site_engineer_id,
                    actor_user_id=current_user.id,
                    ticket_id=ticket.id,
                    notification_type="TICKET_CAMERA_ASSIGNED",
                    title="Camera assigned to your ticket",
                    message=f"{camera_name} is assigned to {ticket.ticket_number}.",
                    metadata_json={
                        "ticket_number": ticket.ticket_number,
                        "camera_profile_id": str(profile.id),
                    },
                )
            self.db.commit()
            self.db.refresh(ticket)
        except Exception:
            self.db.rollback()
            logger.exception(
                "Failed to assign camera | ticket_id=%s",
                ticket_id,
            )
            raise

        return self._to_response(ticket)

    # =========================================================
    # ST-056 / AUTH-10 - COMPETENCY ELIGIBILITY
    # =========================================================

    def _ensure_engineer_eligible(
        self,
        site_engineer: User,
        ticket: Ticket,
    ) -> None:
        from app.modules.competencies.eligibility import (
            get_competency_checks,
        )

        engineer_name = (
            f"{site_engineer.first_name or ''} "
            f"{site_engineer.last_name or ''}"
        ).strip() or site_engineer.email

        if not site_engineer.is_active:
            raise AppException(
                message=(
                    f"{engineer_name} is inactive and cannot be assigned "
                    "tickets."
                ),
                status_code=422,
            )

        check = get_competency_checks(
            self.db,
            [site_engineer.id],
            ticket.application_types,
        )[site_engineer.id]

        if not check.eligible:
            raise AppException(
                message=(
                    f"{engineer_name} cannot be assigned this ticket: "
                    f"{check.label}."
                ),
                status_code=422,
            )

    # =========================================================
    # ASSIGN SITE ENGINEER
    # =========================================================

    def assign_site_engineer(
        self,
        current_user: User,
        ticket_id: UUID,
        site_engineer_id: UUID,
    ) -> TicketResponse:
        logger.info("Came to assign site engineer")
        permission_allowed = has_permission(
            self.db,
            current_user,
            "TICKETS_ASSIGN",
        )
        logger.info(
            "Permission check | user_id=%s | role_id=%s | "
            "TICKETS_ASSIGN=%s",
            current_user.id,
            current_user.role_id,
            permission_allowed,
        )
        if not permission_allowed:
            raise UnauthorizedException()
        logger.info(
            "TICKETS_ASSIGN permission passed"
        )
        logger.info(
            "Assigning site engineer | ticket_id=%s | site_engineer_id=%s",
            ticket_id, site_engineer_id,
        )

        ticket = TicketRepository.get_by_id(
            db=self.db, ticket_id=ticket_id,
        )
        if not ticket:
            raise AppException(
                message="Ticket not found",
                status_code=404,
            )

        site_engineer = TicketRepository.get_site_engineer_by_id(
            db=self.db, site_engineer_id=site_engineer_id,
        )
        if not site_engineer:
            raise AppException(
                message="Site engineer not found",
                status_code=404,
            )

        # ST-056 / AUTH-10: block assignment without valid competency.
        self._ensure_engineer_eligible(site_engineer, ticket)

        self._validate_status_transition(
            current_status=ticket.status,
            new_status="ASSIGNED_TO_SITE_ENGINEER",
            current_user=current_user,
        )

        previous_value = json.dumps(
            model_to_audit_dict(ticket),
            default=str,
        )

        now = now_in_timezone(current_user.timezone)

        try:
            # ---- STAGE STATUS HISTORY ----
            self._record_status_history(
                ticket_id=ticket.id,
                from_status_id=self._get_status_id(ticket.status),
                to_status_id=self._get_status_id(
                    "ASSIGNED_TO_SITE_ENGINEER"
                ),
                changed_by=current_user.id,
                changed_at=now,
            )

            # ---- STAGE TICKET UPDATE ----
            ticket.assigned_site_engineer_id = site_engineer.id
            ticket.status = "ASSIGNED_TO_SITE_ENGINEER"
            ticket.updated_at = now

            ticket = TicketRepository.update(
                db=self.db,
                ticket=ticket,
            )

            # ---- CAPTURE LATEST + CHANGES ----
            latest_value = json.dumps(
                model_to_audit_dict(ticket),
                default=str,
            )

            # ---- STAGE AUDIT LOG ----
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} "
                    f"assigned to site engineer {site_engineer.email}"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=calculate_changes(
                    previous_value,
                    latest_value,
                ),
            )
            # ---- IN-APP NOTIFICATION ----
            assigning_user_name = (
                current_user.name
                or current_user.email
                or "An administrator"
            )

            NotificationService.create_in_transaction(
                db=self.db,
                recipient_user_id=site_engineer.id,
                actor_user_id=current_user.id,
                ticket_id=ticket.id,
                notification_type="TICKET_ASSIGNED",
                title="New ticket assigned to you",
                message=(
                    f"{assigning_user_name} assigned ticket "
                    f"{ticket.ticket_number} - {ticket.title} to you."
                ),
                metadata_json={
                    "ticket_id": str(ticket.id),
                    "ticket_number": ticket.ticket_number,
                    "ticket_title": ticket.title,
                    "assigned_by": str(current_user.id),
                    "assigned_by_name": assigning_user_name,
                    "ticket_status": "ASSIGNED_TO_SITE_ENGINEER",
                },
                created_at=utc_now(),
            )

            # =====================================================
            # PREPARE EMAIL NOTIFICATION
            # =====================================================

            client = ClientRepository(
                self.db
            ).get_by_id(ticket.client_id)

            site = SiteRepository(
                self.db
            ).get_by_id(ticket.site_id)

            engineer_name = (
                f"{site_engineer.first_name} "
                f"{site_engineer.last_name}"
            ).strip()

            location = None

            if site:
                location_parts = [
                    site.address,
                    site.city,
                    site.state,
                    site.country,
                    site.postal_code,
                ]

                location = ", ".join(
                    part
                    for part in location_parts
                    if part
                )

            application_types = (
                ", ".join(ticket.application_types)
                if ticket.application_types
                else None
            )

            due_date = (
                ticket.due_date.isoformat()
                if ticket.due_date
                else None
            )

            subject, body = ticket_assigned_template(
                engineer_name=engineer_name,
                ticket_number=ticket.ticket_number,
                title=ticket.title,
                priority=ticket.priority,
                client_name=(
                    client.name
                    if client
                    else None
                ),
                site_name=(
                    site.name
                    if site
                    else None
                ),
                location=location,
                scope_note=ticket.scope_note,
                due_date=due_date,
                application_types=application_types,
            )

            EmailService.queue_email(
                db=self.db,
                event_type="TICKET_ASSIGNED",
                recipient_email=site_engineer.email,
                subject=subject,
                body=body,
                entity_type="TICKET",
                entity_id=ticket.id,
            )

            # =====================================================
            # SINGLE COMMIT
            # Ticket + history + audit + email notification
            # are committed together.
            # =====================================================

            self.db.commit()
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to assign site engineer | ticket_id=%s",
                ticket_id,
            )

            raise

        return self._to_response(ticket)

    # =========================================================
    # ST-056 - REASSIGN TICKET TO ANOTHER SITE ENGINEER
    # =========================================================

    REASSIGN_ALLOWED_STATUSES = {
        "ASSIGNED_TO_SITE_ENGINEER",
        
    }

    def reassign_site_engineer(
        self,
        current_user: User,
        ticket_id: UUID,
        site_engineer_id: UUID,
        reason: str,
    ) -> TicketResponse:
        if not has_permission(self.db, current_user, "TICKETS_ASSIGN"):
            raise UnauthorizedException()

        reason = (reason or "").strip()
        if not reason:
            raise AppException(
                message="A reason is required to reassign a ticket.",
                status_code=422,
            )

        ticket = TicketRepository.get_by_id(
            db=self.db, ticket_id=ticket_id,
        )
        if not ticket:
            raise AppException(
                message="Ticket not found",
                status_code=404,
            )

        current_status = (ticket.status or "").strip().upper()

        if ticket.assigned_site_engineer_id is None:
            raise AppException(
                message=(
                    "Ticket is not assigned yet. Use Assign instead "
                    "of Reassign."
                ),
                status_code=409,
            )

        if current_status != "ASSIGNED_TO_SITE_ENGINEER":
            raise AppException(
                message=(
                    "Ticket can only be reassigned while awaiting "
                    "the Site Engineer's acceptance or rejection."
                ),
                status_code=409,
            )

        if ticket.assigned_site_engineer_id == site_engineer_id:
            raise AppException(
                message="Ticket is already assigned to this site engineer.",
                status_code=422,
            )

        new_engineer = TicketRepository.get_site_engineer_by_id(
            db=self.db, site_engineer_id=site_engineer_id,
        )
        if not new_engineer:
            raise AppException(
                message="Site engineer not found",
                status_code=404,
            )

        # AUTH-10: the new assignee must hold valid competency.
        self._ensure_engineer_eligible(new_engineer, ticket)

        old_engineer = self.db.scalar(
            select(User).where(User.id == ticket.assigned_site_engineer_id)
        )

        def _name(user: User | None) -> str:
            if user is None:
                return "previous engineer"
            return (
                f"{user.first_name or ''} {user.last_name or ''}"
            ).strip() or user.email

        old_engineer_name = _name(old_engineer)
        new_engineer_name = _name(new_engineer)
        admin_name = current_user.name or current_user.email or "An administrator"

        previous_value = json.dumps(
            model_to_audit_dict(ticket),
            default=str,
        )

        now = now_in_timezone(current_user.timezone)
        new_status = "ASSIGNED_TO_SITE_ENGINEER"

        try:
            # ---- STATUS HISTORY (records who, when and why) ----
            history = self._record_status_history(
                ticket_id=ticket.id,
                from_status_id=self._get_status_id(ticket.status),
                to_status_id=self._get_status_id(new_status),
                changed_by=current_user.id,
                changed_at=now,
                reason=(
                    f"Reassigned from {old_engineer_name} to "
                    f"{new_engineer_name}. Reason: {reason}"
                ),
            )

            # ---- REASSIGNMENT RECORD (shown in the Lifecycle tab) ----
            self.db.add(
                TicketReassignment(
                    id=generate_uuid(),
                    ticket_id=ticket.id,
                    history_id=history.id,
                    from_assignee_id=ticket.assigned_site_engineer_id,
                    to_assignee_id=new_engineer.id,
                    reason=reason,
                    reassigned_by=current_user.id,
                    reassigned_at=now,
                )
            )
            self.db.flush()

            # ---- The previous engineer's planned visit no longer applies.
            schedule = TicketRepository.get_schedule_by_ticket_id(
                self.db,
                ticket.id,
            )

            if schedule is not None:
                schedule_previous_value = json.dumps(
                    model_to_audit_dict(schedule),
                    default=str,
                )

                schedule.is_deleted = True
                schedule.deleted_at = now
                schedule.updated_at = now

                TicketRepository.update_schedule(
                    db=self.db,
                    schedule=schedule,
                )

                schedule_latest_value = json.dumps(
                    model_to_audit_dict(schedule),
                    default=str,
                )

                self.audit_service.save_log(
                    message=(
                        f"Schedule {schedule.schedule_number} deactivated "
                        f"because ticket {ticket.ticket_number} was "
                        f"reassigned. Reason: {reason}"
                    ),
                    user_name=current_user.email,
                    operation=OperationType.UPDATE,
                    module="TICKET_MANAGEMENT",
                    entity_type="TICKET_SCHEDULE",
                    entity_id=schedule.id,
                    previous_value=schedule_previous_value,
                    latest_value=schedule_latest_value,
                    changes=calculate_changes(
                        schedule_previous_value,
                        schedule_latest_value,
                    ),
                )

            # ---- TICKET UPDATE (new engineer must accept again) ----
            ticket.assigned_site_engineer_id = new_engineer.id
            ticket.status = new_status
            ticket.updated_at = now

            ticket = TicketRepository.update(
                db=self.db,
                ticket=ticket,
            )

            latest_value = json.dumps(
                model_to_audit_dict(ticket),
                default=str,
            )

            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} reassigned from "
                    f"{old_engineer.email if old_engineer else 'unknown'} "
                    f"to {new_engineer.email} by {current_user.email}. "
                    f"Reason: {reason}"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=calculate_changes(
                    previous_value,
                    latest_value,
                ),
            )

            # ---- IN-APP NOTIFICATIONS: old and new assignee ----
            if old_engineer is not None:
                NotificationService.create_in_transaction(
                    db=self.db,
                    recipient_user_id=old_engineer.id,
                    actor_user_id=current_user.id,
                    ticket_id=ticket.id,
                    notification_type="TICKET_REASSIGNED",
                    title="Ticket reassigned",
                    message=(
                        f"Your ticket {ticket.ticket_number} was reassigned "
                        f"by Admin due to no response from you. "
                        f"It is now assigned to {new_engineer_name}."
                    ),
                    metadata_json={
                        "ticket_id": str(ticket.id),
                        "ticket_number": ticket.ticket_number,
                        "ticket_title": ticket.title,
                        "notification_action": "TICKET_REASSIGNED_AWAY",
                        "reassigned_from_you": True,
                        "reassigned_by": str(current_user.id),
                        "reassigned_by_name": admin_name,
                        "previous_assignee_id": str(old_engineer.id),
                        "new_assignee_id": str(new_engineer.id),
                        "new_assignee_name": new_engineer_name,
                        "reason": reason,
                    },
                    created_at=utc_now(),
                )

            NotificationService.create_in_transaction(
            db=self.db,
            recipient_user_id=new_engineer.id,
            actor_user_id=current_user.id,
            ticket_id=ticket.id,
            notification_type="TICKET_ASSIGNED",
            title="New ticket assigned to you",
            message=(
                f"{admin_name} assigned ticket "
                f"{ticket.ticket_number} - {ticket.title} to you."
            ),
            metadata_json={
                "ticket_id": str(ticket.id),
                "ticket_number": ticket.ticket_number,
                "ticket_title": ticket.title,
                "assigned_by": str(current_user.id),
                "assigned_by_name": admin_name,
                "ticket_status": new_status,
            },
            created_at=utc_now(),
        )
            # ---- EMAILS (sent after commit) ----
            client = ClientRepository(self.db).get_by_id(ticket.client_id)
            site = SiteRepository(self.db).get_by_id(ticket.site_id)

            location = None
            if site:
                location = ", ".join(
                    part
                    for part in [
                        site.address,
                        site.city,
                        site.state,
                        site.country,
                        site.postal_code,
                    ]
                    if part
                )

            subject, body = ticket_assigned_template(
                engineer_name=new_engineer_name,
                ticket_number=ticket.ticket_number,
                title=ticket.title,
                priority=ticket.priority,
                client_name=client.name if client else None,
                site_name=site.name if site else None,
                location=location,
                scope_note=ticket.scope_note,
                due_date=(
                    ticket.due_date.isoformat() if ticket.due_date else None
                ),
                application_types=(
                    ", ".join(ticket.application_types)
                    if ticket.application_types
                    else None
                ),
            )

            EmailService.queue_email(
                db=self.db,
                event_type="TICKET_ASSIGNED",
                recipient_email=new_engineer.email,
                subject=subject,
                body=body,
                entity_type="TICKET",
                entity_id=ticket.id,
            )

            if old_engineer is not None and old_engineer.email:
                subject, body = ticket_reassigned_away_template(
                    engineer_name=old_engineer_name,
                    ticket_number=ticket.ticket_number,
                    title=ticket.title,
                    new_engineer_name=new_engineer_name,
                    reason=reason,
                )

                EmailService.queue_email(
                    db=self.db,
                    event_type="TICKET_REASSIGNED",
                    recipient_email=old_engineer.email,
                    subject=subject,
                    body=body,
                    entity_type="TICKET",
                    entity_id=ticket.id,
                )

            self.db.commit()
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to reassign ticket | ticket_id=%s",
                ticket_id,
            )

            raise
        return self._to_response(ticket)

    # =========================================================
    # UPDATE STATUS
    # =========================================================

    def update_status(
        self,
        current_user: User,
        ticket_id: UUID,
        status_id: UUID | None = None,
        action: str = "CHANGE_STATUS",
        reason: str | None = None,
    ) -> TicketResponse:

        if not has_permission(self.db, current_user, "TICKETS_STATUS"):
            raise UnauthorizedException()

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        previous_value = json.dumps(
            model_to_audit_dict(ticket),
            default=str,
        )

        action = (action or "CHANGE_STATUS").strip().upper()
        reason = reason.strip() if reason else None
        if action in {"HOLD", "CANCEL"}:
            raise AppException(
                message=(
                    "Use the exception-request endpoint to request "
                    "HOLD or CANCEL."
                ),
                status_code=409,
            )

        if ticket.status in {
            "ON_HOLD_PENDING",
            "CANCELLED_PENDING",
        }:
            raise AppException(
                message=(
                    "This ticket has a pending exception request. "
                    "Normal status changes are not allowed."
                ),
                status_code=409,
            )

        if action not in {"CHANGE_STATUS", "HOLD", "RESUME", "CANCEL"}:
            raise AppException(
                message="Invalid ticket status action.",
                status_code=400,
            )
        # ST-047: Only Admins can perform exception actions.
        if action in {"HOLD", "RESUME", "CANCEL"}:
            role = RoleRepository(self.db).get_by_id(current_user.role_id)

            if (
                role is None
                or role.is_deleted
                or normalize_name(role.name) != "ADMIN"
            ):
                raise AppException(
                    message="Only administrators can hold, resume, or cancel tickets.",
                    status_code=403,
                )
        # Validate the requested action before looking up a target status.
        if action in {"HOLD", "CANCEL"} and not reason:
            raise AppException(
                message="Reason is required for hold or cancellation.",
                status_code=400,
            )

        if ticket.status == "CANCELLED":
            raise AppException(
                message="Cancelled tickets cannot be changed.",
                status_code=400,
            )

        if action == "HOLD":
            if ticket.status == "ON_HOLD":
                raise AppException(
                    message="Ticket is already on hold.",
                    status_code=400,
                )

            target_status = "ON_HOLD"

        elif action == "RESUME":
            if ticket.status != "ON_HOLD":
                raise AppException(
                    message="Only tickets on hold can be resumed.",
                    status_code=400,
                )

            if not ticket.status_before_hold:
                raise AppException(
                    message="Previous ticket status was not saved; cannot resume.",
                    status_code=400,
                )

            target_status = ticket.status_before_hold

        elif action == "CANCEL":
            target_status = "CANCELLED"

        else:
            if status_id is None:
                raise AppException(
                    message="status_id is required.",
                    status_code=400,
                )

            try:
                status_id = UUID(str(status_id).strip())
            except (ValueError, AttributeError, TypeError):
                raise AppException(
                    message="Invalid status ID.",
                    status_code=400,
                )

            workflow_repository = TicketWorkflowRepository()
            new_status_obj = workflow_repository.get_status(
                db=self.db,
                status_id=status_id,
            )

            if not new_status_obj:
                raise AppException(
                    message=f"Ticket status not found: {status_id}",
                    status_code=400,
                )

            target_status = new_status_obj.name

            # REPT-07 (C2): lifecycle statuses only through their own actions.
            self._guard_report_lifecycle_change(
                ticket=ticket,
                target_status=target_status,
            )

            self._validate_status_transition(
                current_status=ticket.status,
                new_status=target_status,
                current_user=current_user,
            )

            # A dropdown status change only works once the real work for
            # that step has been done.
            self._ensure_step_work_done(
                ticket=ticket,
                target_status=target_status,
            )

        workflow_repository = TicketWorkflowRepository()

        old_status_obj = workflow_repository.get_status_by_name(
            db=self.db,
            name=ticket.status,
        )
        if not old_status_obj:
            raise AppException(
                message=f"Current ticket status not found: {ticket.status}",
                status_code=500,
            )

        new_status_obj = workflow_repository.get_status_by_name(
            db=self.db,
            name=target_status,
        )
        if not new_status_obj:
            raise AppException(
                message=f"Ticket status not found: {target_status}",
                status_code=400,
            )
        new_status = new_status_obj.name
        normalized_new_status = new_status.strip().upper()
        normalized_old_status = (ticket.status or "").strip().upper()

        now = now_in_timezone(current_user.timezone)

        try:
            # Save the previous status when holding a ticket.
            if action == "HOLD":
                ticket.status_before_hold = ticket.status
                # ticket.exception_reason = reason

            elif action == "RESUME":
                ticket.status_before_hold = None
                # ticket.exception_reason = None

            elif action == "CANCEL":
                ticket.status_before_hold = None
                # ticket.exception_reason = reason

            # Record status history.
            self._record_status_history(
                ticket_id=ticket.id,
                from_status_id=old_status_obj.id,
                to_status_id=new_status_obj.id,
                changed_by=current_user.id,
                changed_at=now,
                reason=reason if action in {"HOLD", "CANCEL"} else None,
            )

            # ---- STAGE TICKET UPDATE ----
            ticket.status = new_status

            if (
                normalized_new_status == "SITE_ENGINEER_ACCEPTED"
                and ticket.accepted_at is None
            ):
                ticket.accepted_at = now

            
            if (
                normalized_new_status == "SITE_VISITED"
                and ticket.site_visited_at is None
            ):
                ticket.site_visited_at = now

            if (
                "REJECT" in normalized_new_status
                and "ADMIN" in normalized_new_status
                and ticket.report_delivered_at is not None
            ):
                ticket.report_delivered_at = None

            
            if (
                normalized_new_status == "AWAITING_CUSTOMER_ACKNOWLEDGEMENT"
                and ticket.report_delivered_at is None
            ):
                ticket.report_delivered_at = now

            ticket.updated_at = now

            ticket = TicketRepository.update(
                db=self.db,
                ticket=ticket,
            )

           
            latest_value = json.dumps(
                model_to_audit_dict(ticket),
                default=str,
            )

            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} status "
                    f"updated from {old_status_obj.name} "
                    f"to {new_status_obj.name}"
                    f" (action: {action})"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=calculate_changes(
                    previous_value,
                    latest_value,
                ),
            )

            self.db.commit()
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()
            logger.exception(
                "Failed to update ticket status | ticket_id=%s",
                ticket_id,
            )
            raise

        return self._to_response(ticket)


    
    def _schedule_to_response(
        self,
        schedule: TicketSchedule,
    ) -> TicketScheduleResponse:

        # resolve ticket info
        ticket = TicketRepository.get_by_id(
            db=self.db,
            ticket_id=schedule.ticket_id,
        )
        ticket_number = ticket.ticket_number if ticket else None
        ticket_title  = ticket.title if ticket else None

        # resolve creator name
        creator = (
            self.db.query(User)
            .filter(User.id == schedule.created_by)
            .first()
        )
        created_by_name = creator.name if creator else None
        ticket_status = (ticket.status or "").strip().upper() if ticket else None
        visit_completed = ticket is not None and (
            ticket_status == "SITE_VISITED"
            or (
                ticket.site_visited_at is not None
                and ticket_status not in {
                    "NEW",
                    "DRAFT",
                    "ASSIGNED_TO_SITE_ENGINEER",
                    "SITE_ENGINEER_ACCEPTED",
                    "SITE_VISIT_SCHEDULED",
                }
            )
        )

        return TicketScheduleResponse(
            id=schedule.id,
            schedule_number=schedule.schedule_number,
            ticket_id=schedule.ticket_id,
            ticket_number=ticket_number,
            ticket_title=ticket_title,
            scheduled_at=to_timezone(schedule.scheduled_at, "UTC"),
            ticket_status=ticket_status,
            visit_completed=visit_completed,
            description=schedule.description,
            created_by=schedule.created_by,
            created_by_name=created_by_name,
            created_at=schedule.created_at,
            updated_at=schedule.updated_at,
        )

    def _validate_schedule_time(
        self,
        ticket: Ticket,
        current_user: User,
        scheduled_at: datetime,
    ):
        # Normalise both datetimes to naive UTC for a fair comparison.
        #
        # The frontend sends an ISO-8601 string with a UTC offset (e.g.
        # "2026-10-25T11:30:00.000Z").  FastAPI/Pydantic parses it as a
        # timezone-aware datetime (tzinfo=UTC).  We must NOT simply strip
        # tzinfo — that would turn a UTC wall-clock value into a "local"
        # naive value and make future IST times appear to be in the past.
        #
        # Strategy: convert scheduled_at to UTC naive, compare against
        # utc_now() (which is also UTC naive).

        from app.common.utils import utc_now as _utc_now
        from datetime import timezone as _tz

        # Convert scheduled_at → UTC naive
        if scheduled_at.tzinfo is not None:
            scheduled_at_utc = scheduled_at.astimezone(_tz.utc).replace(tzinfo=None)
        else:
            # Treat naive datetimes as UTC (matches how DB values are stored)
            scheduled_at_utc = scheduled_at

        # Current UTC time (naive)
        now_utc = _utc_now()

        # ---------------------------------------------------------
        # 1. Must be future
        # ---------------------------------------------------------
        if scheduled_at_utc <= now_utc:
            raise AppException(
                message="Scheduled time must be in the future.",
                status_code=400,
            )

        
        # REPT-07 / recapture-to-NEW: during a recapture re-visit the visit may
        # be (re)scheduled after the due date, any number of times, until new
        # images are uploaded; the SLA breach still shows.
        from app.modules.tickets.revisit_service import (
            has_waiting_recapture,
            in_recapture_revisit,
        )

        site = SiteRepository(self.db).get_by_id(ticket.site_id)
        visit_timezone = (
            (site.timezone if site else None) or current_user.timezone or "UTC"
        )
        if (
            ticket.due_date is not None
            and to_timezone(scheduled_at_utc, visit_timezone).date() > ticket.due_date
            and not in_recapture_revisit(self.db, ticket)
            and not has_waiting_recapture(self.db, ticket)
        ):
            raise AppException(
                message="Scheduled time cannot be after the ticket due date.",
                status_code=400,
            )

        # ---------------------------------------------------------
        # 3. Engineer cannot have another schedule
        #    at the same exact time
        # ---------------------------------------------------------
        conflict = TicketRepository.get_engineer_schedule_conflict(
            db=self.db,
            site_engineer_id=ticket.assigned_site_engineer_id,
            scheduled_at=scheduled_at_utc,
            exclude_ticket_id=ticket.id,
        )

        if conflict is not None:
            raise AppException(
                message=(
                    "The assigned site engineer already has another site visit "
                    "scheduled at this time."
                ),
                status_code=409,
            )

    
    
    def create_schedule(
        self,
        current_user: User,
        ticket_id: UUID,
        data: TicketScheduleCreate,
    ) -> TicketScheduleResponse:

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
            for_update=True,
        )

        if ticket.assigned_site_engineer_id is None:
            raise AppException(
                message="Ticket is not assigned to a site engineer.",
                status_code=400,
            )

        caller_is_admin = self._caller_is_admin(current_user)
        if (
            ticket.assigned_site_engineer_id != current_user.id
            and not caller_is_admin
        ):
            raise AppException(
                message=(
                    "Only the assigned site engineer "
                    "can schedule the site visit."
                ),
                status_code=403,
            )

        # 1. Check for an existing schedule, including soft-deleted rows.
        previous_schedule = TicketRepository.get_schedule_by_ticket_id(
            self.db,
            ticket_id,
            include_deleted=True,
        )

        is_reactivating_schedule = (
            previous_schedule is not None
            and previous_schedule.is_deleted
        )

        # Pre-set previous_json so it is always defined when the audit log
        # is written below, regardless of which branch is taken.
        schedule_previous_json: str | None = None
        if is_reactivating_schedule and previous_schedule is not None:
            schedule_previous_json = json.dumps(
                model_to_audit_dict(previous_schedule),
                default=str,
            )

        # 2. If no deleted schedule exists, check for an active schedule.
        if not is_reactivating_schedule:
            existing_schedule = TicketRepository.get_schedule_by_ticket_id(
                self.db,
                ticket_id,
            )

            if existing_schedule is not None:
                raise AppException(
                    message="Ticket already has a schedule.",
                    status_code=409,
                )

        # 3. Validate the requested schedule time.
        self._validate_schedule_time(
            ticket=ticket,
            current_user=current_user,
            scheduled_at=data.scheduled_at,
        )

        # 4. Validate the workflow transition.
        self._validate_status_transition(
            current_status=ticket.status,
            new_status="SITE_VISIT_SCHEDULED",
            current_user=current_user,
        )

        now = now_in_timezone(
            current_user.timezone
        )

        scheduled_at = to_timezone(data.scheduled_at, "UTC").replace(tzinfo=None)

        try:
            # 6. Persist the schedule.
            if is_reactivating_schedule and previous_schedule is not None:
                schedule = previous_schedule
                schedule.scheduled_at = scheduled_at
                schedule.description = data.description
                schedule.is_deleted = False
                schedule.deleted_at = None
                schedule.updated_at = now
                TicketRepository.update_schedule(self.db, schedule)
            else:
                schedule = TicketSchedule(
                    id=generate_uuid(),
                    ticket_id=ticket.id,
                    schedule_number=self._generate_schedule_number(),
                    scheduled_at=scheduled_at,
                    description=data.description,
                    created_by=current_user.id,
                    created_at=now,
                )
                TicketRepository.create_schedule(self.db, schedule)

            # 7. Record the ticket status change.
            self._record_status_history(
                ticket_id=ticket.id,
                from_status_id=self._get_status_id(ticket.status),
                to_status_id=self._get_status_id(
                    "SITE_VISIT_SCHEDULED"
                ),
                changed_by=current_user.id,
                changed_at=now,
            )

            ticket.status = "SITE_VISIT_SCHEDULED"
            ticket.updated_at = now

            # Fresh scheduling after a recapture rejection clears the pending
            # re-visit blocker so the engineer can later move to Site Visited.
            from app.modules.tickets.revisit_service import mark_revisit_rescheduled
            mark_revisit_rescheduled(self.db, ticket)

            TicketRepository.update(
                db=self.db,
                ticket=ticket,
            )

            # 8. Record the schedule audit log.
            schedule_latest_dict = model_to_audit_dict(schedule)
            schedule_latest_json = json.dumps(
                schedule_latest_dict,
                default=str,
            )

            self.audit_service.save_log(
                message=(
                    "Schedule "
                    f"{'reactivated' if is_reactivating_schedule else 'created'} "
                    f"successfully for ticket {ticket.ticket_number}"
                ),
                user_name=current_user.email,
                operation=(
                    OperationType.UPDATE
                    if is_reactivating_schedule
                    else OperationType.CREATE
                ),
                module="TICKET_MANAGEMENT",
                entity_type="TICKET_SCHEDULE",
                entity_id=schedule.id,
                previous_value=schedule_previous_json,
                latest_value=schedule_latest_json,
                changes=(
                    calculate_changes(
                        schedule_previous_json,
                        schedule_latest_json,
                    )
                    if is_reactivating_schedule
                    else None
                ),
            )

            # 9. Fetch client and site details for the notification.
            client = ClientRepository(self.db).get_by_id(
                ticket.client_id
            )

            site = SiteRepository(self.db).get_by_id(
                ticket.site_id
            )

            engineer_name = (
                f"{current_user.first_name} "
                f"{current_user.last_name}"
            ).strip()

            location = None

            if site:
                location_parts = [
                    site.address,
                    site.city,
                    site.state,
                    site.country,
                    site.postal_code,
                ]

                location = ", ".join(
                    part for part in location_parts if part
                )

            if not client:
                raise AppException(
                    message="Client not found for this ticket.",
                    status_code=404,
                )

            if not client.email:
                raise AppException(
                    message="Client email is not configured.",
                    status_code=400,
                )

            visit_time = to_timezone(
                schedule.scheduled_at,
                (site.timezone if site else None) or current_user.timezone or "UTC",
            )
            subject, body = site_visit_scheduled_template(
                client_name=client.name,
                ticket_number=ticket.ticket_number,
                title=ticket.title,
                site_name=site.name if site else None,
                location=location,
                scheduled_at=visit_time.isoformat(),
                engineer_name=engineer_name,
                description=schedule.description,
            )

            EmailService.queue_email(
                db=self.db,
                event_type="SITE_VISIT_SCHEDULED",
                recipient_email=client.email,
                subject=subject,
                body=body,
                entity_type="TICKET",
                entity_id=ticket.id,
            )

            if ticket.assigned_site_engineer_id == current_user.id:
                message = (
                    f"{engineer_name or current_user.email} scheduled the "
                    "site visit for "
                    f"{ticket.ticket_number} on {visit_time:%d %b %Y at %I:%M %p %Z}."
                )
                if ticket.camera_profile_id is None:
                    message += " Assign a camera before the visit."
                self._notify_admins_of_engineer_progress(
                    ticket=ticket,
                    current_user=current_user,
                    notification_type="TICKET_SITE_VISIT_SCHEDULED",
                    title="Site engineer scheduled the visit",
                    message=message,
                )

            # 10. Commit all database changes.
            self.db.commit()
            self.db.refresh(schedule)

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to schedule ticket | ticket_id=%s",
                ticket_id,
            )
            raise

        return self._schedule_to_response(schedule)



    def reschedule(
        self,
        current_user: User,
        ticket_id: UUID,
        data: TicketScheduleUpdate,
    ) -> TicketScheduleResponse:
        """
        Update the existing schedule for a ticket.

        Rules:
          - Ticket must exist and be visible to the caller.
          - Ticket must be assigned to the current user (the site engineer).
          - Ticket status must be SITE_VISIT_SCHEDULED.
          - A schedule row must already exist.
          - New scheduled_at must pass the same time validations
            (future, <= due_date, no engineer conflict).
        """

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        if ticket.assigned_site_engineer_id is None:
            raise AppException(
                message="Ticket is not assigned to a site engineer.",
                status_code=400,
            )

        if (
            ticket.assigned_site_engineer_id != current_user.id
            and not self._caller_is_admin(current_user)
        ):
            raise AppException(
                message=(
                    "Only the assigned site engineer "
                    "can reschedule the site visit."
                ),
                status_code=403,
            )

        if ticket.status != "SITE_VISIT_SCHEDULED":
            raise AppException(
                message=(
                    "Only a ticket with a scheduled site visit "
                    "can be rescheduled."
                ),
                status_code=400,
            )

        schedule = TicketRepository.get_schedule_by_ticket_id(
            self.db,
            ticket_id,
        )

        if schedule is None:
            raise AppException(
                message="Schedule not found for this ticket.",
                status_code=404,
            )

        

        new_scheduled_at = (
            data.scheduled_at
            if data.scheduled_at is not None
            else schedule.scheduled_at
        )

        # Keep the stored description unchanged unless a legacy caller
        # explicitly sends a replacement. The reschedule drawer sends only
        # scheduled_at and reason.
        new_description = (
            data.description
            if data.description is not None
            else schedule.description
        )

        reason = (data.reason or "").strip()
        if not reason:
            raise AppException(
                message="Please provide a reason for rescheduling.",
                status_code=400,
            )
        if len(reason) > 500:
            raise AppException(
                message="Reschedule reason cannot exceed 500 characters.",
                status_code=400,
            )

        # ---------------------------------------------------------
        # Same time validations as create_schedule
        # ---------------------------------------------------------

        self._validate_schedule_time(
            ticket=ticket,
            current_user=current_user,
            scheduled_at=new_scheduled_at,
        )

        previous_scheduled_at = schedule.scheduled_at
        previous_value = json.dumps(
            model_to_audit_dict(schedule),
            default=str,
        )

        now = now_in_timezone(current_user.timezone)

        new_scheduled_at = to_timezone(new_scheduled_at, "UTC").replace(tzinfo=None)
        if new_scheduled_at == schedule.scheduled_at:
            raise AppException(
                message="Choose a different visit time.", status_code=409
            )

        try:
            # ---- STAGE SCHEDULE UPDATE ----
            schedule.scheduled_at = new_scheduled_at
            # Do not overwrite the stored description when rescheduling.
            # Preserve backward compatibility for callers explicitly sending it.
            if data.description is not None:
                schedule.description = new_description
            schedule.updated_at = now

            # REPT-07 (Option B): this reschedule satisfies a pending re-visit.
            from app.modules.tickets.revisit_service import mark_revisit_rescheduled
            mark_revisit_rescheduled(self.db, ticket)

            TicketRepository.update_schedule(
                db=self.db,
                schedule=schedule,
            )

            
            ticket.updated_at = now
            TicketRepository.update(
                db=self.db,
                ticket=ticket,
            )

            # ---- CAPTURE LATEST + CHANGES ----
            latest_value = json.dumps(
                model_to_audit_dict(schedule),
                default=str,
            )

            # ---- STAGE AUDIT LOG ----
            audit_message = (
                f"Schedule {schedule.schedule_number} "
                f"rescheduled for ticket {ticket.ticket_number}. "
                f"Reason: {reason}"
            )

            self.audit_service.save_log(
                message=audit_message,
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET_SCHEDULE",
                entity_id=schedule.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=calculate_changes(
                    previous_value,
                    latest_value,
                ),
            )

            # Queue the revised appointment using the existing email event.

            client = ClientRepository(self.db).get_by_id(
                ticket.client_id
            )
            site = SiteRepository(self.db).get_by_id(
                ticket.site_id
            )

            engineer_name = (
                f"{current_user.first_name} "
                f"{current_user.last_name}"
            ).strip()

            location = None
            if site:
                location_parts = [
                    site.address,
                    site.city,
                    site.state,
                    site.country,
                    site.postal_code,
                ]
                location = ", ".join(
                    p for p in location_parts if p
                )

            if not client:
                raise AppException(
                    message="Client not found for this ticket.",
                    status_code=404,
                )

            if not client.email:
                raise AppException(
                    message="Client email is not configured.",
                    status_code=400,
                )

            subject, body = site_visit_scheduled_template(
                client_name=client.name,
                ticket_number=ticket.ticket_number,
                title=ticket.title,
                site_name=site.name if site else None,
                location=location,
                scheduled_at=to_timezone(
                    schedule.scheduled_at,
                    (
                        (site.timezone if site else None)
                        or current_user.timezone
                        or "UTC"
                    ),
                ).isoformat(),
                engineer_name=engineer_name,
                description=schedule.description,
                previous_scheduled_at=to_timezone(
                    previous_scheduled_at,
                    (
                        (site.timezone if site else None)
                        or current_user.timezone
                        or "UTC"
                    ),
                ).isoformat(),
            )

            EmailService.queue_email(
                db=self.db,
                event_type="SITE_VISIT_SCHEDULED",
                recipient_email=client.email,
                subject=subject,
                body=body,
                entity_type="TICKET",
                entity_id=ticket.id,
            )

            # ---- SINGLE COMMIT ----
            self.db.commit()
            self.db.refresh(schedule)

        except Exception:
            self.db.rollback()
            logger.exception(
                "Failed to reschedule ticket | ticket_id=%s",
                ticket_id,
            )
            raise

        return self._schedule_to_response(schedule)

    def _generate_schedule_number(self) -> str:

        last_number = TicketRepository.get_latest_schedule_number(
            self.db
        )

        if not last_number:
            next_number = 1
        else:
            try:
                next_number = (
                    int(last_number.replace("SCH", "")) + 1
                )
            except (ValueError, AttributeError):
                next_number = 1

        return f"SCH{next_number:06d}"

    def get_schedule(
        self,
        current_user: User,
        ticket_id: UUID,
    ) -> TicketScheduleResponse:

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        schedule = (
            TicketRepository.get_schedule_by_ticket_id(
                self.db,
                ticket.id,
            )
        )

        if schedule is None:
            raise AppException(
                message="Schedule not found for this ticket.",
                status_code=404,
            )

        response = self._schedule_to_response(schedule)
        if ticket.assigned_site_engineer_id != current_user.id:
            return response

        logs = self.db.scalars(
            select(ApplicationLog)
            .where(
                ApplicationLog.entity_type == "TICKET_SCHEDULE",
                ApplicationLog.entity_id == schedule.id,
                ApplicationLog.operation == OperationType.UPDATE.value,
            )
            .order_by(ApplicationLog.timestamp.desc(), ApplicationLog.id.desc())
        )
        for log in logs:
            _, separator, reason = (log.message or "").partition(". Reason: ")
            if not separator:
                continue
            try:
                previous = datetime.fromisoformat(
                    json.loads(log.previous_value)["scheduled_at"]
                )
                latest = datetime.fromisoformat(
                    json.loads(log.latest_value)["scheduled_at"]
                )
            except (KeyError, TypeError, ValueError):
                continue
            response.history.append(
                TicketScheduleChange(
                    id=log.id,
                    previous_scheduled_at=to_timezone(previous, "UTC"),
                    scheduled_at=to_timezone(latest, "UTC"),
                    reason=reason,
                    changed_by=log.user_name,
                    changed_at=to_timezone(log.timestamp, "UTC"),
                )
            )
        return response

    def get_all_schedules(
        self,
        current_user: User,
        mine: bool = False,
    ) -> list[TicketScheduleResponse]:

        if mine:
            schedules = TicketRepository.get_schedules_for_site_engineer(
                self.db, current_user.id
            )
        elif is_data_unrestricted(self.db, current_user):
            # No explicit client/site restriction, subject to endpoint permission.
            schedules = TicketRepository.get_all_schedules(self.db)
        elif is_admin_family(self.db, current_user):
            # ADMIN children see schedules for their explicit client/site grants.
            # No global VIEW_ALL permission or engineer assignment is required.
            permitted_sites = set()
            for client_id in allowed_client_ids(self.db, current_user):
                permitted_sites.update(
                    allowed_site_ids(self.db, current_user, client_id)
                )
            schedules = TicketRepository.get_schedules_by_sites(
                self.db, permitted_sites
            )
        else:
            schedules = (
                TicketRepository.get_schedules_for_site_engineer(
                    self.db,
                    current_user.id,
                )
            )

        return [
            self._schedule_to_response(schedule)
            for schedule in schedules
        ]

    def get_site_engineer_schedules(
        self,
        current_user: User,
        start: datetime,
        end: datetime,
    ) -> list[TicketScheduleResponse]:
        """The engineer's own visits in naive-UTC [start, end), sorted by time.

        Used by the engineer dashboard calendar.
        """
        schedules = TicketRepository.get_schedules_for_site_engineer(
            self.db, current_user.id, start, end
        )
        return [self._schedule_to_response(schedule) for schedule in schedules]

    def _notify_admins_of_engineer_progress(
        self,
        *,
        ticket: Ticket,
        current_user: User,
        notification_type: str,
        title: str,
        message: str,
    ) -> None:
        parent_role = aliased(Role)
        recipients = self.db.scalars(
            select(User)
            .join(Role, Role.id == User.role_id)
            .outerjoin(parent_role, parent_role.id == Role.parent_id)
            .where(
                User.is_active.is_(True),
                User.is_deleted.is_(False),
                User.id != current_user.id,
                Role.is_deleted.is_(False),
                func.upper(func.replace(func.trim(Role.name), " ", "_")).in_(
                    ("ADMIN", "ADMINISTRATOR", "SUPER_ADMIN")
                )
                | (
                    parent_role.is_deleted.is_(False)
                    & (func.upper(func.trim(parent_role.name)) == "ADMIN")
                ),
            )
        ).all()

        for recipient in recipients:
            if not can_view_all(self.db, recipient, "tickets"):
                continue
            if not (
                self._caller_is_admin(recipient)
                or has_permission(self.db, recipient, "TICKETS_ASSIGN")
            ):
                continue
            try:
                assert_site_visible(
                    self.db, recipient, ticket.client_id, ticket.site_id
                )
            except AppException:
                continue

            NotificationService.create_in_transaction(
                db=self.db,
                recipient_user_id=recipient.id,
                actor_user_id=current_user.id,
                ticket_id=ticket.id,
                notification_type=notification_type,
                title=title,
                message=message,
                metadata_json={"ticket_number": ticket.ticket_number},
            )

    def accept_ticket(
        self,
        current_user: User,
        ticket_id: UUID,
    ) -> TicketResponse:

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
            for_update=True,
        )

        if ticket.assigned_site_engineer_id is None:
            raise AppException(
                message="Ticket is not assigned to a site engineer.",
                status_code=400,
            )

        if ticket.assigned_site_engineer_id != current_user.id:
            raise AppException(
                message="Only the assigned site engineer can accept this ticket.",
                status_code=403,
            )

        self._validate_status_transition(
            current_status=ticket.status,
            new_status="SITE_ENGINEER_ACCEPTED",
            current_user=current_user,
        )

        previous_value = json.dumps(
            model_to_audit_dict(ticket),
            default=str,
        )

        now = now_in_timezone(current_user.timezone)

        try:
            # ---- STAGE STATUS HISTORY ----
            self._record_status_history(
                ticket_id=ticket.id,
                from_status_id=self._get_status_id(ticket.status),
                to_status_id=self._get_status_id("SITE_ENGINEER_ACCEPTED"),
                changed_by=current_user.id,
                changed_at=now,
            )

            # ---- STAGE TICKET UPDATE ----
            ticket.status = "SITE_ENGINEER_ACCEPTED"
            ticket.accepted_at = ticket.accepted_at or now
            ticket.updated_at = now


            ticket = TicketRepository.update(
                db=self.db,
                ticket=ticket,
            )

            # ---- CAPTURE LATEST + CHANGES ----
            latest_value = json.dumps(
                model_to_audit_dict(ticket),
                default=str,
            )

            # ---- STAGE AUDIT LOG ----
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} accepted "
                    f"by site engineer"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=calculate_changes(previous_value, latest_value),
            )

            engineer_name = current_user.name or current_user.email
            self._notify_admins_of_engineer_progress(
                ticket=ticket,
                current_user=current_user,
                notification_type="TICKET_ACCEPTED",
                title="Site engineer accepted the ticket",
                message=f"{engineer_name} accepted {ticket.ticket_number}.",
            )

            # ---- SINGLE COMMIT ----
            self.db.commit()
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()
            logger.exception(
                "Failed to accept ticket | ticket_id=%s",
                ticket_id,
            )
            raise

        return self._to_response(ticket)

    def reject_ticket(
        self,
        current_user: User,
        ticket_id: UUID,
        reason: str,
    ) -> TicketResponse:

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        if ticket.assigned_site_engineer_id is None:
            raise AppException(
                message="Ticket is not assigned to a site engineer.",
                status_code=400,
            )

        if ticket.assigned_site_engineer_id != current_user.id:
            raise AppException(
                message=(
                    "Only the assigned site engineer "
                    "can reject this ticket."
                ),
                status_code=403,
            )

        if ticket.status != "ASSIGNED_TO_SITE_ENGINEER":
            raise AppException(
                message=(
                    "Only a newly assigned ticket "
                    "can be rejected."
                ),
                status_code=400,
            )

        self._validate_status_transition(
            current_status=ticket.status,
            new_status="NEW",
            current_user=current_user,
        )

        previous_value = json.dumps(
            model_to_audit_dict(ticket),
            default=str,
        )

        now = now_in_timezone(
            current_user.timezone
        )

        try:
            # ---- STATUS HISTORY ----
            self._record_status_history(
                ticket_id=ticket.id,
                from_status_id=self._get_status_id(
                    ticket.status
                ),
                to_status_id=self._get_status_id(
                    "NEW"
                ),
                changed_by=current_user.id,
                changed_at=now,
                reason=f"Assignment rejected by Site Engineer. Reason: {reason}",
            )

            # ---- UPDATE TICKET ----
            ticket.assigned_site_engineer_id = None
            ticket.status = "NEW"
            ticket.updated_at = now

            ticket = TicketRepository.update(
                db=self.db,
                ticket=ticket,
            )

            # ---- AUDIT ----
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} "
                    f"assignment rejected by "
                    f"{current_user.email}. "
                    f"Reason: {reason}"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_value,
                latest_value=json.dumps(
                    model_to_audit_dict(ticket),
                    default=str,
                ),
                changes=calculate_changes(
                    previous_value,
                    json.dumps(
                        model_to_audit_dict(ticket),
                        default=str,
                    ),
                ),
            )

            self.db.commit()
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to reject ticket | ticket_id=%s",
                ticket_id,
            )

            raise

        return self._to_response(ticket)


    def unassign_ticket(
        self,
        current_user: User,
        ticket_id: UUID,
        reason: str,
    ) -> TicketResponse:

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        if ticket.assigned_site_engineer_id is None:
            raise AppException(
                message="Ticket is not assigned to a site engineer.",
                status_code=400,
            )

        # Only these statuses allow a ticket to be unassigned.
        unassign_allowed_statuses = {
            "ASSIGNED_TO_SITE_ENGINEER",
            "SITE_ENGINEER_ACCEPTED",
        }

        if (ticket.status or "").strip().upper() == "SITE_VISIT_SCHEDULED":
            raise AppException(
                message=(
                    "A scheduled ticket cannot be unassigned. "
                    "Reschedule the visit if the date needs to change."
                ),
                status_code=400,
            )

        if ticket.status not in unassign_allowed_statuses:
            raise AppException(
                message=(
                    "Ticket cannot be unassigned once the site visit "
                    "has been completed or the ticket has progressed further."
                ),
                status_code=400,
            )

        # Before acceptance: require the unassignment permission.
        if ticket.status == "ASSIGNED_TO_SITE_ENGINEER":
            if not has_permission(
                self.db,
                current_user,
                "TICKETS_UNASSIGN",
            ):
                raise AppException(
                    message=(
                        "You do not have permission to unassign "
                        "this ticket before the site engineer accepts it."
                    ),
                    status_code=403,
                )

        # After acceptance: only the assigned site engineer may unassign.
        else:
            if ticket.assigned_site_engineer_id != current_user.id:
                raise AppException(
                    message=(
                        "Only the assigned site engineer "
                        "can unassign this ticket."
                    ),
                    status_code=403,
                )

        # Validate the dedicated unassignment transition.
        self._validate_status_transition(
            current_status=ticket.status,
            new_status="NEW",
            current_user=current_user,
            allow_unassign=True,
        )

        previous_value = json.dumps(
            model_to_audit_dict(ticket),
            default=str,
        )

        now = now_in_timezone(current_user.timezone)

        try:
            # 1. Record ticket status history before changing the status.
            self._record_status_history(
                ticket_id=ticket.id,
                from_status_id=self._get_status_id(ticket.status),
                to_status_id=self._get_status_id("NEW"),
                changed_by=current_user.id,
                changed_at=now,
            )

            # 2. Find the active schedule for this ticket.
            schedule = TicketRepository.get_schedule_by_ticket_id(
                self.db,
                ticket.id,
            )

            # 3. Soft-delete the schedule if one exists.
            if schedule is not None:
                schedule_previous_value = json.dumps(
                    model_to_audit_dict(schedule),
                    default=str,
                )

                schedule.is_deleted = True
                schedule.deleted_at = now
                schedule.updated_at = now

                TicketRepository.update_schedule(
                    db=self.db,
                    schedule=schedule,
                )

                schedule_latest_value = json.dumps(
                    model_to_audit_dict(schedule),
                    default=str,
                )

                # Record the schedule change in the audit trail.
                self.audit_service.save_log(
                    message=(
                        f"Schedule {schedule.schedule_number} deactivated "
                        f"because ticket {ticket.ticket_number} was "
                        f"unassigned. Reason: {reason}"
                    ),
                    user_name=current_user.email,
                    operation=OperationType.UPDATE,
                    module="TICKET_MANAGEMENT",
                    entity_type="TICKET_SCHEDULE",
                    entity_id=schedule.id,
                    previous_value=schedule_previous_value,
                    latest_value=schedule_latest_value,
                    changes=calculate_changes(
                        schedule_previous_value,
                        schedule_latest_value,
                    ),
                )

            # 4. Clear the engineer assignment and update the ticket.
            ticket.assigned_site_engineer_id = None
            ticket.status = "NEW"
            ticket.updated_at = now

            ticket = TicketRepository.update(
                db=self.db,
                ticket=ticket,
            )

            latest_value = json.dumps(
                model_to_audit_dict(ticket),
                default=str,
            )

            # 5. Record the ticket unassignment audit log.
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} "
                    f"unassigned by {current_user.email}. "
                    f"Reason: {reason}"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=calculate_changes(
                    previous_value,
                    latest_value,
                ),
            )

            # 6. Commit all changes in one transaction.
            self.db.commit()
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to unassign ticket | ticket_id=%s",
                ticket_id,
            )
            raise

        return self._to_response(ticket)



    def _upload_to_storage(
        self,
        storage_key: str,
        content: bytes,
        content_type: str | None,
    ) -> str:
        """
        Upload bytes to MinIO under `storage_key`.

        Must return the storage key of the stored object.
        """

        raise NotImplementedError(
            "Wire _upload_to_storage() to your existing "
            "MinIO utility."
        )

    def _delete_from_storage(
        self,
        storage_key: str,
    ) -> None:
        """
        Delete the object stored under `storage_key` from MinIO.
        """

        raise NotImplementedError(
            "Wire _delete_from_storage() to your existing "
            "MinIO utility."
        )


    # =========================================================
    # GET TICKET ATTACHMENTS
    # =========================================================

    
    def get_ticket_attachments(
        self,
        current_user: User,
        ticket_id: UUID,
    ) -> list[TicketAttachmentResponse]:
        records = self.get_attachments(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        return [
            self._attachment_to_response(record)
            for record in records
        ]

    def delete_attachment(
        self,
        current_user: User,
        ticket_id: UUID,
        attachment_id: UUID,
    ) -> None:

        attachment = TicketRepository.get_attachment_by_id(
            db=self.db,
            attachment_id=attachment_id,
        )

        if not attachment:
            raise AppException(message="Attachment not found")

        # 2. Verify the attachment belongs to the requested ticket.
        if (
            attachment.parent_id != ticket_id
            or attachment.parent_type != FileParentType.TICKETS
            or attachment.purpose != FilePurpose.ATTACHMENT.value
            or attachment.is_deleted
        ):
            raise AppException(message="Attachment not found")

        # 3. Verify that the ticket exists and the user can access it.
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        # 4. Only the uploader or a user with ticket-wide visibility
        # can delete this attachment.
        if (
            attachment.uploaded_by != current_user.id
            and not can_view_all(
                self.db,
                current_user,
                "tickets",
            )
        ):
            raise UnauthorizedException()

        # 5. Capture the original attachment state for auditing.
        previous_value = json.dumps(
            model_to_audit_dict(attachment),
            default=str,
        )

        # Preserve the storage path before changing metadata.
        storage_key = attachment.storage_path

        now = now_in_timezone(current_user.timezone)
        deleted_at = utc_now()

        # 6. Delete the physical file from MinIO first.
        try:
            minio_delete(storage_key)

            logger.info(
                "Attachment deleted from MinIO | "
                "ticket_id=%s | attachment_id=%s | storage_key=%s",
                ticket_id,
                attachment_id,
                storage_key,
            )

        except Exception as exc:
            logger.exception(
                "MinIO deletion failed | ticket_id=%s | "
                "attachment_id=%s | storage_key=%s",
                ticket_id,
                attachment_id,
                storage_key,
            )
            raise AppException(
                message="Failed to delete attachment from storage",
            ) from exc

        # 7. Soft-delete FileMaster metadata and record the audit log.
        try:
            TicketRepository.soft_delete_attachment(
                db=self.db,
                attachment=attachment,
                deleted_at=deleted_at,
                updated_at=now,
            )

            self.audit_service.save_log(
                message=(
                    f"Attachment {attachment.file_name} "
                    f"deleted from ticket {ticket.ticket_number}"
                ),
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET_ATTACHMENT",
                entity_id=attachment.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            # commit the updates to the FileMaster table
            self.db.commit()

            logger.info(
                "Attachment soft-deleted in FileMaster | "
                "ticket_id=%s | attachment_id=%s",
                ticket_id,
                attachment_id,
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "MinIO file deleted, but FileMaster update or audit "
                "logging failed | ticket_id=%s | attachment_id=%s",
                ticket_id,
                attachment_id,
            )
            raise
   

    @staticmethod
    def _sla_naive_datetime(value: datetime | None) -> datetime | None:
        """Normalize DB/local SLA timestamps to comparable naive datetimes."""
        if value is None:
            return None

        return value.replace(tzinfo=None) if value.tzinfo is not None else value

    def _get_ticket_hold_intervals(
        self,
        ticket_id: UUID,
    ) -> tuple[list[tuple[datetime, datetime | None]], datetime | None]:
        """Build ON_HOLD intervals and cancellation time from status history."""
        history = TicketRepository.get_history(self.db, ticket_id)
        workflow_repository = TicketWorkflowRepository()
        status_names: dict[UUID, str] = {}

        def status_name(status_id: UUID | None) -> str | None:
            if status_id is None:
                return None
            if status_id not in status_names:
                status_obj = workflow_repository.get_status(
                    db=self.db,
                    status_id=status_id,
                )
                status_names[status_id] = (
                    status_obj.name.strip().upper() if status_obj else ""
                )
            return status_names[status_id]

        intervals: list[tuple[datetime, datetime | None]] = []
        hold_started_at: datetime | None = None
        cancelled_at: datetime | None = None

        for item in history:
            changed_at = self._sla_naive_datetime(item.changed_at)
            if changed_at is None:
                continue

            from_name = status_name(item.from_status_id)
            to_name = status_name(item.to_status_id)

            if to_name == "CANCELLED" and cancelled_at is None:
                cancelled_at = changed_at

            if to_name == "ON_HOLD" and hold_started_at is None:
                hold_started_at = changed_at
            elif from_name == "ON_HOLD" and hold_started_at is not None:
                if changed_at >= hold_started_at:
                    intervals.append((hold_started_at, changed_at))
                hold_started_at = None

        if hold_started_at is not None:
            intervals.append((hold_started_at, None))

        return intervals, cancelled_at

    def _calculate_sla_milestone(
        self,
        start_at: datetime | None,
        end_at: datetime | None,
        limit_hours: int,
        current_time: datetime,
        hold_intervals: list[tuple[datetime, datetime | None]],
        ticket_status: str,
        cancelled_at: datetime | None = None,
    ) -> TicketSLAMilestoneResponse:
        """Calculate SLA using active time only; ON_HOLD time is excluded."""
        status_now = (ticket_status or "").strip().upper()
        current = self._sla_naive_datetime(current_time)
        start = self._sla_naive_datetime(start_at)
        end = self._sla_naive_datetime(end_at)

        if start is None:
            return TicketSLAMilestoneResponse(
                status="CANCELLED" if status_now == "CANCELLED" else "NOT_STARTED",
                start_at=start_at,
                end_at=end_at,
                limit_hours=limit_hours,
            )

        # Freeze unfinished milestones at the actual cancellation timestamp,
        # rather than allowing elapsed time to keep growing after cancellation.
        if end is not None:
            effective_end = end
        elif status_now == "CANCELLED" and cancelled_at is not None:
            effective_end = self._sla_naive_datetime(cancelled_at) or current
        else:
            effective_end = current
        if effective_end is None:
            effective_end = start
        if effective_end < start:
            effective_end = start

        paused_seconds = 0.0
        for hold_start_raw, hold_end_raw in hold_intervals:
            hold_start = self._sla_naive_datetime(hold_start_raw)
            hold_end = self._sla_naive_datetime(hold_end_raw) or effective_end
            if hold_start is None:
                continue
            overlap_start = max(start, hold_start)
            overlap_end = min(effective_end, hold_end)
            if overlap_end > overlap_start:
                paused_seconds += (overlap_end - overlap_start).total_seconds()

        wall_elapsed_seconds = max(0.0, (effective_end - start).total_seconds())
        active_elapsed_seconds = max(0.0, wall_elapsed_seconds - paused_seconds)
        elapsed_hours = active_elapsed_seconds / 3600
        adjusted_deadline = start + timedelta(
            hours=limit_hours, seconds=paused_seconds
        )

        # Completed milestones keep their final result even if the ticket is
        # subsequently put on hold or cancelled.
        if end is not None:
            status = "COMPLIANT" if elapsed_hours <= limit_hours else "BREACHED"
        elif status_now == "CANCELLED":
            status = "CANCELLED"
        elif status_now == "ON_HOLD":
            status = "PAUSED"
        elif elapsed_hours > limit_hours:
            status = "BREACHED"
        else:
            status = "PENDING"

        remaining_hours = None
        breach_hours = None
        if status in {"PENDING", "PAUSED"}:
            remaining_hours = max(0.0, limit_hours - elapsed_hours)
        elif status == "BREACHED":
            breach_hours = max(0.0, elapsed_hours - limit_hours)

        return TicketSLAMilestoneResponse(
            status=status,
            start_at=start_at,
            end_at=end_at,
            deadline_at=adjusted_deadline,
            elapsed_hours=round(elapsed_hours, 2),
            limit_hours=limit_hours,
            remaining_hours=(
                round(remaining_hours, 2) if remaining_hours is not None else None
            ),
            breach_hours=round(breach_hours, 2) if breach_hours is not None else None,
        )

    def get_ticket_sla(
        self,
        current_user: User,
        ticket_id: UUID,
    ) -> TicketSLAResponse:

        # Check ticket existence and visibility using the
        # existing ticket access logic.
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        # Resolve SLA configuration:
        # ticket.client_id -> contract -> SLA
        contract_repository = ContractRepository(self.db)
        sla_repository = SLARepository(self.db)

        contract = contract_repository.get_by_client_id(
            ticket.client_id,
        )

        if contract is None:
            raise AppException(
                message="No active contract found for this ticket's client.",
                status_code=404,
            )

        sla = sla_repository.get_by_contract_id(
            contract.id,
        )

        if sla is None:
            raise AppException(
                message="No active SLA configuration found for this contract.",
                status_code=404,
            )

        current_time = now_in_timezone(
            current_user.timezone,
        )
        hold_intervals, cancelled_at = self._get_ticket_hold_intervals(ticket.id)
        # Cancellation normally comes from status history. For older/incomplete
        # history rows, update_status() also stamps updated_at during cancellation,
        # so use that timestamp as a safe fallback rather than the viewing time.
        if (
            cancelled_at is None
            and (ticket.status or "").strip().upper() == "CANCELLED"
        ):
            cancelled_at = ticket.updated_at

        return TicketSLAResponse(
            ticket_id=ticket.id,
            ticket_number=ticket.ticket_number,

            # Ticket creation -> Engineer accepts
            time_to_accept=self._calculate_sla_milestone(
                start_at=ticket.created_at,
                end_at=ticket.accepted_at,
                limit_hours=sla.time_to_accept,
                current_time=current_time,
                hold_intervals=hold_intervals,
                ticket_status=ticket.status,
                cancelled_at=cancelled_at,
            ),

            # Engineer accepts -> Engineer reaches site
            time_to_visit=self._calculate_sla_milestone(
                start_at=ticket.accepted_at,
                end_at=ticket.site_visited_at,
                limit_hours=sla.time_to_visit,
                current_time=current_time,
                hold_intervals=hold_intervals,
                ticket_status=ticket.status,
                cancelled_at=cancelled_at,
            ),

            # Engineer reaches site -> Report delivered
            time_to_report=self._calculate_sla_milestone(
                start_at=ticket.site_visited_at,
                end_at=ticket.report_delivered_at,
                limit_hours=sla.time_to_report,
                current_time=current_time,
                hold_intervals=hold_intervals,
                ticket_status=ticket.status,
                cancelled_at=cancelled_at,
            ),
        )

    def _require_admin(self, current_user: User) -> None:
        role = RoleRepository(self.db).get_by_id(current_user.role_id)

        if (
            role is None
            or role.is_deleted
            or normalize_name(role.name) not in {"ADMIN", "ADMINISTRATOR"}
        ):
            raise AppException(
                message="Only administrators can perform this action.",
                status_code=403,
            )

    def _require_assigned_engineer(
        self,
        current_user: User,
        ticket: Ticket,
    ) -> None:
        if ticket.assigned_site_engineer_id != current_user.id:
            raise AppException(
                message="Only the assigned Site Engineer can respond.",
                status_code=403,
            )

    @staticmethod
    def _is_ticket_in_site_engineer_custody(ticket: Ticket) -> bool:
        """Return True only while the assigned engineer owns the active work."""
        engineer_work_statuses = {
            "ASSIGNED_TO_SITE_ENGINEER",
            "SITE_ENGINEER_ACCEPTED",
            "SITE_VISIT_SCHEDULED",
            "SITE_VISITED",
            "IMAGES_UPLOADED",
            "ANALYSIS_COMPLETE",
            "REPORT_DRAFTED",
        }
        status = (ticket.status or "").strip().upper()
        return (
            bool(ticket.assigned_site_engineer_id)
            and status in engineer_work_statuses
        )

    def _apply_exception_status(
        self,
        ticket: Ticket,
        target_status: str,
        current_user: User,
        reason: str,
    ) -> None:
        workflow_repository = TicketWorkflowRepository()

        old_status = workflow_repository.get_status_by_name(
            db=self.db,
            name=ticket.status,
        )
        new_status = workflow_repository.get_status_by_name(
            db=self.db,
            name=target_status,
        )

        if not old_status or not new_status:
            raise AppException(
                message="Ticket status configuration is missing.",
                status_code=500,
            )

        now = now_in_timezone(current_user.timezone)

        self._record_status_history(
            ticket_id=ticket.id,
            from_status_id=old_status.id,
            to_status_id=new_status.id,
            changed_by=current_user.id,
            changed_at=now,
            reason=reason,
        )

        ticket.status = target_status
        ticket.updated_at = now

        TicketRepository.update(
            db=self.db,
            ticket=ticket,
        )

    def _restore_exception_previous_status(
        self,
        ticket: Ticket,
        request: TicketExceptionRequest,
        current_user: User,
        reason: str,
    ) -> None:
        previous_status = request.previous_status

        self._apply_exception_status(
            ticket=ticket,
            target_status=previous_status,
            current_user=current_user,
            reason=reason,
        )

        if request.requested_action == "HOLD":
            ticket.status_before_hold = None

    def create_exception_request(
        self,
        current_user: User,
        ticket_id: UUID,
        data: ExceptionRequestCreate,
    ):
        self._require_admin(current_user)

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        current_status = (ticket.status or "").strip().upper()
        if current_status in {
            "ON_HOLD",
            "ON_HOLD_PENDING",
            "CANCELLED",
            "CANCELLED_PENDING",
        }:
            raise AppException(
                message=(
                    f"Cannot request {data.action} for a ticket in "
                    f"{ticket.status}."
                ),
                status_code=409,
            )

        if TicketRepository.get_active_exception_request(
            self.db,
            ticket.id,
        ):
            raise AppException(
                message="An active exception request already exists for this ticket.",
                status_code=409,
            )

        reason = data.reason.strip()
        if not reason:
            raise AppException(
                message="Reason is required.",
                status_code=400,
            )

        previous_status = ticket.status
        requires_engineer_response = self._is_ticket_in_site_engineer_custody(
            ticket
        )
        final_status = "ON_HOLD" if data.action == "HOLD" else "CANCELLED"
        request_status = (
            "PENDING_ENGINEER_RESPONSE"
            if requires_engineer_response
            else "COMPLETED"
        )

        now = now_in_timezone(current_user.timezone)

        request = TicketExceptionRequest(
            ticket_id=ticket.id,
            requested_action=data.action,
            previous_status=previous_status,
            request_reason=reason,
            request_status=request_status,
            requested_by=current_user.id,
            requested_at=now,
            created_at=now,
            updated_at=now,
        )

        email_notification = None

        try:
            TicketRepository.create_exception_request(
                self.db,
                request,
            )

            if data.action == "HOLD":
                ticket.status_before_hold = previous_status
            elif data.action == "CANCEL":
                ticket.status_before_hold = None

            if requires_engineer_response:
                # Only tickets currently in the assigned engineer's work queue
                # enter the pending state and notify that assigned engineer.
                pending_status = (
                    "ON_HOLD_PENDING"
                    if data.action == "HOLD"
                    else "CANCELLED_PENDING"
                )
                self._apply_exception_status(
                    ticket=ticket,
                    target_status=pending_status,
                    current_user=current_user,
                    reason=reason,
                )

                site_engineer = TicketRepository.get_site_engineer_by_id(
                    db=self.db,
                    site_engineer_id=ticket.assigned_site_engineer_id,
                )

                if site_engineer:
                    actor_name = current_user.name or "An administrator"
                    action_label = data.action.upper()
                    NotificationService.create_in_transaction(
                        db=self.db,
                        recipient_user_id=site_engineer.id,
                        actor_user_id=current_user.id,
                        ticket_id=ticket.id,
                        notification_type=f"TICKET_{action_label}_REQUEST_CREATED",
                        title=f"New {action_label} request",
                        message=(
                            f"{actor_name} requested {action_label} for "
                            f"{ticket.ticket_number}: {reason}"
                        ),
                        metadata_json={
                            "ticket_id": str(ticket.id),
                            "ticket_number": ticket.ticket_number,
                            "action": action_label,
                        },
                        created_at=utc_now(),
                    )

                    if site_engineer.email:
                        engineer_name = (
                            f"{site_engineer.first_name} "
                            f"{site_engineer.last_name}"
                        ).strip()

                        subject, body = ticket_exception_request_template(
                            engineer_name=engineer_name,
                            ticket_number=ticket.ticket_number,
                            title=ticket.title,
                            action=data.action,
                            reason=reason,
                        )

                        EmailService.queue_email(
                            db=self.db,
                            event_type=f"TICKET_{data.action.upper()}_REQUESTED",
                            recipient_email=site_engineer.email,
                            subject=subject,
                            body=body,
                            entity_type="TICKET",
                            entity_id=ticket.id,
                        )
                else:
                    logger.warning(
                        "Assigned Site Engineer could not be loaded for "
                        "exception request | "
                        "ticket_id=%s | site_engineer_id=%s",
                        ticket.id,
                        ticket.assigned_site_engineer_id,
                    )
            else:
                # Before assignment or after the engineer has handed the report
                # to Admin, apply the requested final status immediately.
                self._apply_exception_status(
                    ticket=ticket,
                    target_status=final_status,
                    current_user=current_user,
                    reason=reason,
                )
                request.admin_decision = "PROCEED"
                request.admin_decision_reason = reason
                request.decided_by = current_user.id
                request.decided_at = now

            self.db.commit()
            self.db.refresh(request)
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()
            logger.exception("Failed to create ticket exception request")
            raise

        return request

    def get_exception_request(
        self,
        current_user: User,
        ticket_id: UUID,
    ):
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        request = TicketRepository.get_active_exception_request(
            self.db,
            ticket.id,
        )

        if request:
            return request

        # Return the most recent request, including completed/withdrawn,
        # when no active request exists.
        from sqlalchemy import select

        return self.db.scalar(
            select(TicketExceptionRequest)
            .where(TicketExceptionRequest.ticket_id == ticket.id)
            .order_by(TicketExceptionRequest.requested_at.desc())
            .limit(1)
        )
    def get_exception_requests(
        self,
        current_user: User,
        ticket_id: UUID,
    ):
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        return TicketRepository.get_exception_requests(
            self.db,
            ticket.id,
        )

    def acknowledge_exception_request(
        self,
        current_user: User,
        ticket_id: UUID,
        data: EngineerAcknowledgeRequest,
    ):
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )
        self._require_assigned_engineer(current_user, ticket)

        request = TicketRepository.get_active_exception_request(
            self.db,
            ticket.id,
        )

        if not request or request.request_status != "PENDING_ENGINEER_RESPONSE":
            raise AppException(
                message="No request is awaiting acknowledgement.",
                status_code=409,
            )

        now = now_in_timezone(current_user.timezone)

        try:
            request.acknowledged_by = current_user.id
            request.acknowledged_at = now

            reason = (
                f"Engineer acknowledged Admin's {request.requested_action} request."
            )
            if data.remarks and data.remarks.strip():
                reason += f" Remarks: {data.remarks.strip()}"

            if request.requested_action == "HOLD":
                final_status = "ON_HOLD"
            else:
                final_status = "CANCELLED"

            self._apply_exception_status(
                ticket=ticket,
                target_status=final_status,
                current_user=current_user,
                reason=reason,
            )

            request.request_status = "COMPLETED"
            request.admin_decision = "PROCEED"
            request.admin_decision_reason = (
                "Engineer acknowledged without reporting a conflict."
            )
            request.decided_by = request.requested_by
            request.decided_at = now
            request.updated_at = now

            if request.requested_action == "CANCEL":
                ticket.status_before_hold = None

            action_label = request.requested_action.upper()
            final_status_label = (
                "ON_HOLD" if request.requested_action == "HOLD" else "CANCELLED"
            )
            NotificationService.create_in_transaction(
                db=self.db,
                recipient_user_id=request.requested_by,
                actor_user_id=current_user.id,
                ticket_id=ticket.id,
                notification_type="TICKET_EXCEPTION_ENGINEER_ACKNOWLEDGED",
                title=f"Site Engineer acknowledged {action_label} request",
                message=(
                    f"{current_user.name or 'The assigned Site Engineer'} "
                    f"acknowledged the {action_label} request for "
                    f"{ticket.ticket_number}. The ticket is now {final_status_label}."
                ),
                metadata_json={
                    "ticket_id": str(ticket.id),
                    "ticket_number": ticket.ticket_number,
                    "action": action_label,
                    "ticket_status": final_status_label,
                    "acknowledged_by": str(current_user.id),
                },
                created_at=utc_now(),
            )

            self.db.commit()
            self.db.refresh(request)

            return request

        except Exception:
            self.db.rollback()
            logger.exception("Failed to acknowledge exception request")
            raise

    def report_exception_conflict(
        self,
        current_user: User,
        ticket_id: UUID,
        data: EngineerConflictRequest,
    ):
        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )
        self._require_assigned_engineer(current_user, ticket)

        request = TicketRepository.get_active_exception_request(
            self.db,
            ticket.id,
        )

        if not request or request.request_status != "PENDING_ENGINEER_RESPONSE":
            raise AppException(
                message="No active request is available for conflict reporting.",
                status_code=409,
            )

        now = now_in_timezone(current_user.timezone)

        request.conflict_type = data.conflict_type
        request.conflict_reason = data.reason.strip()
        request.conflict_reported_by = current_user.id
        request.conflict_reported_at = now
        request.request_status = "CONFLICT_REPORTED"
        request.updated_at = now

        NotificationService.create_in_transaction(
            db=self.db,
            recipient_user_id=request.requested_by,
            actor_user_id=current_user.id,
            ticket_id=ticket.id,
            notification_type="TICKET_EXCEPTION_RESPONSE_SUBMITTED",
            title="Site Engineer response received",
            message=(
                f"{current_user.name or 'The assigned Site Engineer'} submitted "
                f"a response for {ticket.ticket_number}. "
                f"Visit situation: {data.conflict_type}. {data.reason.strip()}"
            ),
            metadata_json={
                "ticket_id": str(ticket.id),
                "ticket_number": ticket.ticket_number,
                "visit_situation": data.conflict_type,
            },
            created_at=utc_now(),
        )

        self.db.commit()
        self.db.refresh(request)

        return request
    def decide_exception_request(
        self,
        current_user: User,
        ticket_id: UUID,
        data: AdminExceptionDecision,
    ):
        self._require_admin(current_user)

        ticket = self.get_ticket(
            current_user=current_user,
            ticket_id=ticket_id,
        )

        request = TicketRepository.get_active_exception_request(
            self.db,
            ticket.id,
        )

        if not request:
            raise AppException(
                message="No active exception request found.",
                status_code=404,
            )

        if request.request_status != "CONFLICT_REPORTED":
            raise AppException(
                message="The request is not awaiting an Admin decision.",
                status_code=409,
            )

        admin_reason = data.reason.strip()
        if not admin_reason:
            raise AppException(
                message="Admin remarks are required.",
                status_code=400,
            )

        if data.decision == "PROCEED":
            target_status = (
                "ON_HOLD"
                if request.requested_action == "HOLD"
                else "CANCELLED"
            )

            self._apply_exception_status(
                ticket=ticket,
                target_status=target_status,
                current_user=current_user,
                reason=admin_reason,
            )

            if request.requested_action == "CANCEL":
                ticket.status_before_hold = None

            request.request_status = "COMPLETED"

        elif data.decision == "WITHDRAW":
            self._restore_exception_previous_status(
                ticket=ticket,
                request=request,
                current_user=current_user,
                reason=admin_reason,
            )
            request.request_status = "WITHDRAWN"

        now = now_in_timezone(current_user.timezone)

        request.admin_decision = data.decision
        request.admin_decision_reason = admin_reason
        request.decided_by = current_user.id
        request.decided_at = now
        request.updated_at = now

        email_notification = None

        try:
            # Notify the same Site Engineer assigned to this ticket about
            # the Admin's final decision. Queue with the decision transaction.
            if ticket.assigned_site_engineer_id:
                site_engineer = TicketRepository.get_site_engineer_by_id(
                    db=self.db,
                    site_engineer_id=ticket.assigned_site_engineer_id,
                )

                if site_engineer:
                    action_label = request.requested_action.upper()
                    decision_title = (
                        f"{action_label} request approved"
                        if data.decision == "PROCEED"
                        else f"{action_label} request withdrawn"
                    )
                    decision_message = (
                        f"Admin chose to proceed with {action_label} for "
                        f"{ticket.ticket_number}. Admin remarks: {admin_reason}"
                        if data.decision == "PROCEED"
                        else f"Admin withdrew the {action_label} request for "
                        f"{ticket.ticket_number}. Admin remarks: {admin_reason}"
                    )
                    NotificationService.create_in_transaction(
                        db=self.db,
                        recipient_user_id=site_engineer.id,
                        actor_user_id=current_user.id,
                        ticket_id=ticket.id,
                        notification_type="TICKET_EXCEPTION_DECISION_MADE",
                        title=decision_title,
                        message=decision_message,
                        metadata_json={
                            "ticket_id": str(ticket.id),
                            "ticket_number": ticket.ticket_number,
                            "action": action_label,
                            "decision": data.decision,
                        },
                        created_at=utc_now(),
                    )

                    if site_engineer.email:
                        engineer_name = (
                            f"{site_engineer.first_name} "
                            f"{site_engineer.last_name}"
                        ).strip()

                        subject, body = ticket_exception_decision_template(
                            engineer_name=engineer_name,
                            ticket_number=ticket.ticket_number,
                            title=ticket.title,
                            action=request.requested_action,
                            decision=data.decision,
                            admin_reason=admin_reason,
                            engineer_situation=request.conflict_type,
                            engineer_explanation=request.conflict_reason,
                        )

                        EmailService.queue_email(
                            db=self.db,
                            event_type="TICKET_EXCEPTION_REQUEST_DECIDED",
                            recipient_email=site_engineer.email,
                            subject=subject,
                            body=body,
                            entity_type="TICKET",
                            entity_id=ticket.id,
                        )
                else:
                    logger.warning(
                        "Could not find assigned Site Engineer email for "
                        "Admin decision | "
                        "ticket_id=%s | site_engineer_id=%s",
                        ticket.id,
                        ticket.assigned_site_engineer_id,
                    )
            else:
                logger.warning(
                    "No Site Engineer is assigned; Admin decision email was not "
                    "queued | "
                    "ticket_id=%s",
                    ticket.id,
                )

            self.db.commit()
            self.db.refresh(request)
            self.db.refresh(ticket)

        except Exception:
            self.db.rollback()
            logger.exception("Failed to save Admin exception decision")
            raise

        return request
