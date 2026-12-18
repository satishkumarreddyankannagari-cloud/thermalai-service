"""
REPT-07 report lifecycle after admin approval:
APPROVED -> REPORT_SHARED -> AWAITING_CUSTOMER_ACKNOWLEDGEMENT (admin shares)
         -> CLOSED (customer acknowledges)

Follows TicketService conventions: workflow-validated transitions, history in
the actor's local time, audit logs, one commit per operation.
Roles are re-checked here because seed_permissions.py grants every permission
to every role.
"""

import json
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.utils import normalize_name, now_in_timezone, utc_now
from app.core.access import allowed_site_ids, has_permission
from app.core.exceptions import AppException
from app.modules.assets.models import Asset
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import calculate_changes, model_to_audit_dict
from app.modules.clients.models import Client
from app.modules.email_notifications.service import EmailService
from app.modules.email_notifications.templates import (
    report_released_template,
)
from app.modules.inspections.models import (
    Inspection,
    InspectionReportVersion,
    ReleasedReportVersion,
)
from app.modules.notifications.service import NotificationService
from app.modules.roles.repository import RoleRepository
from app.modules.sites.models import Site
from app.modules.tickets.models import (
    ReportAcknowledgement,
    Ticket,
)
from app.modules.tickets.repository import TicketRepository
from app.modules.tickets.schemas import (
    ReadyToShareInspection,
    ReadyToShareListResponse,
    ReadyToShareTicket,
    TicketResponse,
)
from app.modules.tickets.service import TicketService
from app.modules.users.access_scopes import UserAccessScope
from app.modules.users.models import User

STATUS_APPROVED = "APPROVED"
STATUS_REPORT_SHARED = "REPORT_SHARED"
STATUS_AWAITING_ACK = "AWAITING_CUSTOMER_ACKNOWLEDGEMENT"
STATUS_CLOSED = "CLOSED"

# Ticket statuses from report sharing onwards.
REPORT_SHARED_STATUSES = (STATUS_REPORT_SHARED, STATUS_AWAITING_ACK, STATUS_CLOSED)

INSPECTION_APPROVED = "APPROVED"


def _norm(value: str | None) -> str:
    return (value or "").strip().upper().replace(" ", "_")


def is_site_customer(
    user: User | None, ticket: Ticket | None, db: Session | None = None
) -> bool:
    """Check customer identity and site grants, including multi-site assignments."""
    if user is None or ticket is None:
        return False
    if db is None:
        # Backwards-compatible fallback for legacy call sites.
        return user.client_id == ticket.client_id and user.site_id == ticket.site_id
    from app.core.access import allowed_site_ids

    return ticket.site_id in allowed_site_ids(db, user, ticket.client_id)


def _parse_iso(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


class ReportLifecycleService:
    def __init__(self, db: Session):
        self.db = db
        self.ticket_service = TicketService(db)
        self.audit_service = ApplicationLogService(db)

    # =========================================================
    # GUARDS
    # =========================================================

    def _role_name(self, user: User) -> str | None:
        if not user.role_id:
            return None
        role = RoleRepository(self.db).get_by_id(user.role_id)
        if role is None or role.is_deleted:
            return None
        return normalize_name(role.name)

    def _require_admin(self, user: User) -> None:
        if self._role_name(user) != "ADMIN":
            raise AppException(
                message="Only administrators can share reports with customers.",
                status_code=403,
            )

    def _lock_ticket(self, ticket_id: UUID) -> Ticket | None:
        # Row lock: concurrent share/acknowledge calls wait, then see the new status.
        return self.db.scalar(
            select(Ticket)
            .where(
                Ticket.id == ticket_id,
                Ticket.is_deleted.is_(False),
            )
            .with_for_update()
        )

    def _active_inspections(self, ticket_id: UUID) -> list[Inspection]:
        # Sorted in Python: ORDER BY on the large report_details rows hits MySQL "Out of sort memory".
        rows = list(
            self.db.scalars(
                select(Inspection).where(
                    Inspection.ticket_id == ticket_id,
                    Inspection.is_deleted.is_(False),
                )
            ).all()
        )
        return sorted(rows, key=lambda i: i.created_at)

    @staticmethod
    def _share_blocker(inspections: list[Inspection]) -> str | None:
        """Why a ticket cannot be shared yet, or None if it can."""
        if not inspections:
            return "This ticket has no inspection reports."
        pending = [i for i in inspections if i.status != INSPECTION_APPROVED]
        if pending:
            listed = ", ".join(f"{i.inspection_number} ({i.status})" for i in pending)
            return (
                "All inspection reports must be approved before sharing. "
                f"Not approved yet: {listed}."
            )
        return None

    # =========================================================
    # READY-TO-SHARE LIST (admin Reports page)
    # =========================================================

    def list_ready_to_share(self, current_user: User) -> ReadyToShareListResponse:
        """APPROVED tickets with their reports; can_share is False until all are approved."""
        self._require_admin(current_user)

        tickets = list(
            self.db.scalars(
                select(Ticket).where(
                    Ticket.status == STATUS_APPROVED,
                    Ticket.is_deleted.is_(False),
                )
            ).all()
        )
        tickets.sort(key=lambda t: t.updated_at or t.created_at, reverse=True)

        items: list[ReadyToShareTicket] = []
        for ticket in tickets:
            inspections = self._active_inspections(ticket.id)

            rows: list[ReadyToShareInspection] = []
            latest_approval: datetime | None = None
            for insp in inspections:
                asset = self.db.get(Asset, insp.asset_id)
                rd = insp.report_details or {}
                approved_at = (
                    _parse_iso(rd.get("approved_at"))
                    if insp.status == INSPECTION_APPROVED
                    else None
                )
                if approved_at and (
                    latest_approval is None or approved_at > latest_approval
                ):
                    latest_approval = approved_at
                rows.append(
                    ReadyToShareInspection(
                        id=insp.id,
                        inspection_number=insp.inspection_number,
                        asset_id=insp.asset_id,
                        asset_name=asset.name if asset else None,
                        asset_code=asset.code if asset else None,
                        application_type=insp.application_type,
                        status=insp.status,
                        approved_by=rd.get("approved_by") if approved_at else None,
                        approved_at=approved_at,
                    )
                )

            client = self.db.get(Client, ticket.client_id)
            site = self.db.get(Site, ticket.site_id)
            customer = self.db.get(User, ticket.customer_user_id)
            blocker = self._share_blocker(inspections)
            if blocker is None and not self._report_release_recipients(ticket):
                blocker = (
                    "Cannot share reports because this ticket's client and site "
                    "have no active customer contact with permission to view reports."
                )

            items.append(
                ReadyToShareTicket(
                    id=ticket.id,
                    ticket_number=ticket.ticket_number,
                    title=ticket.title,
                    client_id=ticket.client_id,
                    client_name=client.name if client else None,
                    site_id=ticket.site_id,
                    site_name=site.name if site else None,
                    customer_user_id=ticket.customer_user_id,
                    customer_user_name=customer.name if customer else None,
                    status=ticket.status,
                    approved_at=latest_approval,
                    can_share=blocker is None,
                    blocked_reason=blocker,
                    inspections=rows,
                )
            )

        return ReadyToShareListResponse(tickets=items, total=len(items))

    def _report_release_recipients(
        self,
        ticket: Ticket,
    ) -> list[User]:
        """Active Customer users entitled to reports for this ticket's client/site."""
        if ticket.client_id is None or ticket.site_id is None:
            return []

        scoped_user_ids = select(UserAccessScope.user_id).where(
            UserAccessScope.client_id == ticket.client_id,
        )
        candidates = list(
            self.db.scalars(
                select(User).where(
                    or_(
                        User.client_id == ticket.client_id,
                        User.id.in_(scoped_user_ids),
                        User.id == ticket.customer_user_id,
                    ),
                    User.is_active.is_(True),
                    User.is_deleted.is_(False),
                )
            ).all()
        )

        recipients: list[User] = []
        seen: set[UUID] = set()
        for user in candidates:
            if user.id in seen:
                continue
            if self._role_name(user) != "CUSTOMER":
                continue
            if ticket.site_id not in allowed_site_ids(self.db, user, ticket.client_id):
                continue
            if not has_permission(
                self.db,
                user,
                "INSPECTIONS_CUSTOMER_REPORTS_VIEW",
            ):
                continue
            seen.add(user.id)
            recipients.append(user)
        return recipients

    def _queue_report_release_notifications(
        self,
        *,
        ticket: Ticket,
        inspections: list[Inspection],
        current_user: User,
    ) -> None:
        """
        Create portal notifications and email queue records.
        The caller owns the transaction and commits once.
        """
        recipients = self._report_release_recipients(ticket)

        if not recipients:
            raise AppException(
                message=(
                    "Cannot share reports because this ticket's client "
                    "and site have no active customer contact with "
                    "permission to view reports."
                ),
                status_code=409,
            )

        site = self.db.get(Site, ticket.site_id)
        created_at = utc_now()
        report_count = len(inspections)

        for recipient in recipients:
            subject, body = report_released_template(
                recipient_name=recipient.name or "Customer",
                ticket_number=ticket.ticket_number,
                ticket_title=ticket.title,
                site_name=site.name if site else None,
                report_count=report_count,
            )

            NotificationService.create_in_transaction(
                db=self.db,
                recipient_user_id=recipient.id,
                actor_user_id=current_user.id,
                ticket_id=ticket.id,
                notification_type="REPORT_RELEASED",
                title="Inspection reports are available",
                message=(
                    f"The approved reports for ticket "
                    f"{ticket.ticket_number} are now available. "
                    "Open Reports to review the findings and "
                    "acknowledge receipt."
                ),
                metadata_json={
                    "ticket_number": ticket.ticket_number,
                    "report_count": report_count,
                },
                created_at=created_at,
            )

            EmailService.queue_email(
                db=self.db,
                event_type="REPORT_RELEASED",
                entity_type="TICKET",
                entity_id=ticket.id,
                recipient_email=recipient.email,
                subject=subject,
                body=body,
            )

    # =========================================================
    # SHARE REPORT
    # =========================================================

    def share_report(self, current_user: User, ticket_id: UUID) -> TicketResponse:
        """APPROVED -> REPORT_SHARED -> AWAITING_CUSTOMER_ACKNOWLEDGEMENT, in one transaction."""
        self._require_admin(current_user)

        ticket = self._lock_ticket(ticket_id)
        if ticket is None:
            raise AppException(message="Ticket not found", status_code=404)

        current = _norm(ticket.status)
        if current in REPORT_SHARED_STATUSES:
            raise AppException(
                message=f"The report for ticket {ticket.ticket_number} has already been shared.",
                status_code=409,
            )
        if current != STATUS_APPROVED:
            raise AppException(
                message=(
                    f"Only approved tickets can be shared. "
                    f"Ticket {ticket.ticket_number} is {ticket.status}."
                ),
                status_code=409,
            )

        inspections = self._active_inspections(ticket.id)
        blocker = self._share_blocker(inspections)
        if blocker:
            raise AppException(message=blocker, status_code=409)

        self.ticket_service._validate_status_transition(
            current_status=STATUS_APPROVED,
            new_status=STATUS_REPORT_SHARED,
            current_user=current_user,
        )
        self.ticket_service._validate_status_transition(
            current_status=STATUS_REPORT_SHARED,
            new_status=STATUS_AWAITING_ACK,
            current_user=current_user,
        )

        approved_id = self.ticket_service._get_status_id(STATUS_APPROVED)
        shared_id = self.ticket_service._get_status_id(STATUS_REPORT_SHARED)
        awaiting_id = self.ticket_service._get_status_id(STATUS_AWAITING_ACK)

        previous_value = json.dumps(model_to_audit_dict(ticket), default=str)
        now = now_in_timezone(current_user.timezone)
        report_numbers = ", ".join(i.inspection_number for i in inspections)

        try:
            self.ticket_service._record_status_history(
                ticket_id=ticket.id,
                from_status_id=approved_id,
                to_status_id=shared_id,
                changed_by=current_user.id,
                changed_at=now,
                reason=f"Report shared with the customer ({report_numbers})",
            )
            self.ticket_service._record_status_history(
                ticket_id=ticket.id,
                from_status_id=shared_id,
                to_status_id=awaiting_id,
                changed_by=current_user.id,
                # +1s keeps the two steps in order in the lifecycle tab.
                changed_at=now + timedelta(seconds=1),
                reason="Awaiting customer acknowledgement",
            )

            ticket.status = STATUS_AWAITING_ACK
            if ticket.report_delivered_at is None:
                ticket.report_delivered_at = now
            ticket.updated_at = now
            self.db.flush()

            # ── REPT-10: Auto-create a ReleasedReportVersion for each inspection ──
            # This runs inside the same transaction so it rolls back if anything fails.
            from app.common.utils import generate_uuid
            from app.modules.inspections.service import InspectionService

            insp_service = InspectionService(self.db)
            from app.modules.inspections.released_storage import (
                ReleasedReportStorageError,
                store_released_pdf,
            )

            for insp in inspections:
                # Only create if no released version exists yet
                existing_ver = self.db.scalar(
                    select(ReleasedReportVersion).where(
                        ReleasedReportVersion.inspection_id == insp.id,
                        ReleasedReportVersion.is_current == True,
                    )
                )
                if existing_ver:
                    continue
                try:
                    pdf_bytes, checksum = insp_service.seal_released_pdf(
                        insp.id,
                        released_at=now,
                    )
                    storage_url = store_released_pdf(pdf_bytes, insp.id, 1)
                except ReleasedReportStorageError as exc:
                    raise AppException(message=str(exc), status_code=503) from exc
                released_ver = ReleasedReportVersion(
                    id=generate_uuid(),
                    inspection_id=insp.id,
                    version_number=1,
                    sha256_checksum=checksum,
                    released_at=now,
                    released_by=current_user.id,
                    is_current=True,
                    pdf_storage_url=storage_url,
                )
                self.db.add(released_ver)
            # ── end REPT-10 ──────────────────────────────────────────────────

            self._queue_report_release_notifications(
                ticket=ticket,
                inspections=inspections,
                current_user=current_user,
            )

            latest_value = json.dumps(model_to_audit_dict(ticket), default=str)
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} report shared with the customer: "
                    f"{STATUS_APPROVED} -> {STATUS_REPORT_SHARED} -> {STATUS_AWAITING_ACK} "
                    f"(reports: {report_numbers})"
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

            self.db.commit()
            self.db.refresh(ticket)
        except Exception:
            self.db.rollback()
            raise

        return self.ticket_service._to_response(ticket)

    # =========================================================
    # ACKNOWLEDGE REPORT (customer)
    # =========================================================

    def _require_ticket_customer(self, user: User) -> str:
        role = self._role_name(user)
        if role != "CUSTOMER":
            # Staff may not acknowledge on the customer's behalf (TC_ACK_049/051).
            raise AppException(
                message="Only the customer can acknowledge the report.",
                status_code=403,
            )
        return role

    def _approved_versions(self, inspections: list[Inspection]) -> list[dict]:
        """The exact approved report snapshot of each inspection (TC_ACK_036)."""
        versions = []
        for insp in inspections:
            rows = self.db.scalars(
                select(InspectionReportVersion).where(
                    InspectionReportVersion.inspection_id == insp.id,
                    InspectionReportVersion.version_status == "APPROVED",
                )
            ).all()
            latest = max(
                rows,
                key=lambda v: (v.reviewed_at or v.created_at, v.version_number),
                default=None,
            )
            versions.append(
                {
                    "inspection_id": str(insp.id),
                    "inspection_number": insp.inspection_number,
                    "report_version_id": str(latest.id) if latest else None,
                    "version_number": latest.version_number if latest else None,
                }
            )
        return versions

    def acknowledge_report(
        self,
        current_user: User,
        ticket_id: UUID,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> TicketResponse:
        """
        AWAITING_CUSTOMER_ACKNOWLEDGEMENT -> CLOSED by the ticket's customer, in
        one transaction. Who and when come from the server only.
        """
        role = self._require_ticket_customer(current_user)

        ticket = self._lock_ticket(ticket_id)
        # 404, not 403: do not confirm other companies' tickets exist.
        if ticket is None:
            raise AppException(message="Ticket not found", status_code=404)
        if not is_site_customer(current_user, ticket, self.db):
            raise AppException(
                message="Only a customer of this ticket's site can acknowledge its report.",
                status_code=403,
            )

        existing = TicketRepository.get_acknowledgement(self.db, ticket.id)
        if existing is not None:
            raise AppException(
                message=(
                    f"The report for ticket {ticket.ticket_number} was already "
                    f"acknowledged by {existing.user_name}."
                ),
                status_code=409,
            )

        if _norm(ticket.status) != STATUS_AWAITING_ACK:
            raise AppException(
                message=(
                    f"The report for ticket {ticket.ticket_number} is not awaiting "
                    f"acknowledgement (current status: {ticket.status})."
                ),
                status_code=409,
            )

        self.ticket_service._validate_status_transition(
            current_status=STATUS_AWAITING_ACK,
            new_status=STATUS_CLOSED,
            current_user=current_user,
        )

        awaiting_id = self.ticket_service._get_status_id(STATUS_AWAITING_ACK)
        closed_id = self.ticket_service._get_status_id(STATUS_CLOSED)
        inspections = [
            i
            for i in self._active_inspections(ticket.id)
            if i.status == INSPECTION_APPROVED
        ]
        previous_ticket = json.dumps(model_to_audit_dict(ticket), default=str)

        acknowledged_at = utc_now()
        history_now = now_in_timezone(current_user.timezone)

        try:
            acknowledgement = ReportAcknowledgement(
                ticket_id=ticket.id,
                acknowledged_by=current_user.id,
                user_name=current_user.name or current_user.email,
                user_email=current_user.email,
                user_role=role,
                acknowledged_at=acknowledged_at,
                report_versions=self._approved_versions(inspections),
                ip_address=ip_address,
                user_agent=(user_agent or "")[:500] or None,
            )
            self.db.add(acknowledgement)
            self.db.flush()  # unique ticket_id: a concurrent duplicate fails here

            self.ticket_service._record_status_history(
                ticket_id=ticket.id,
                from_status_id=awaiting_id,
                to_status_id=closed_id,
                changed_by=current_user.id,
                changed_at=history_now,
                reason=f"Report acknowledged by {acknowledgement.user_name}",
            )

            ticket.status = STATUS_CLOSED
            ticket.updated_at = history_now
            self.db.flush()

            self.audit_service.save_log(
                message=(
                    f"Report for ticket {ticket.ticket_number} acknowledged by "
                    f"{acknowledgement.user_name}"
                ),
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="TICKET_MANAGEMENT",
                entity_type="REPORT_ACKNOWLEDGEMENT",
                entity_id=acknowledgement.id,
                previous_value=None,
                latest_value=json.dumps(
                    model_to_audit_dict(acknowledgement), default=str
                ),
                changes=None,
            )

            latest_ticket = json.dumps(model_to_audit_dict(ticket), default=str)
            self.audit_service.save_log(
                message=(
                    f"Ticket {ticket.ticket_number} status updated from "
                    f"{STATUS_AWAITING_ACK} to {STATUS_CLOSED} "
                    "(action: CUSTOMER_ACKNOWLEDGED)"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="TICKET_MANAGEMENT",
                entity_type="TICKET",
                entity_id=ticket.id,
                previous_value=previous_ticket,
                latest_value=latest_ticket,
                changes=calculate_changes(previous_ticket, latest_ticket),
            )

            self.db.commit()
            self.db.refresh(ticket)
        except IntegrityError:
            self.db.rollback()
            raise AppException(
                message=(
                    f"The report for ticket {ticket.ticket_number} has already "
                    "been acknowledged."
                ),
                status_code=409,
            )
        except Exception:
            self.db.rollback()
            raise

        return self.ticket_service._to_response(ticket)
