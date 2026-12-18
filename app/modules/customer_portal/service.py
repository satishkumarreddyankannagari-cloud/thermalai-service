"""Customer portal: inspection history, upcoming visits, asset findings, follow-up requests."""

from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.common.utils import generate_uuid, normalize_name, utc_now
from app.core.access import allowed_client_ids, allowed_site_ids, is_data_unrestricted
from app.modules.approval_workflow.service import ApprovalWorkflowService
from app.modules.assets.models import Asset
from app.modules.customer_portal.schemas import (
    AssetFindingItem,
    AssetFindingsResponse,
    AssetNameplate,
    CustomerDashboardAsset,
    CustomerDashboardResponse,
    CustomerDashboardSite,
    CustomerDashboardSummary,
    CustomerHistoryItem,
    CustomerHistoryResponse,
    CustomerScheduleResponse,
    CustomerVisitItem,
    ServiceRequestCreate,
    ServiceRequestItem,
    ServiceRequestListResponse,
    ServiceRequestResponse,
)
from app.modules.customer_portal.models import CustomerServiceRequest
from app.modules.inspections.models import Inspection
from app.modules.notifications.service import NotificationService
from app.modules.roles.models import Role
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket, TicketAsset, TicketSchedule
from app.modules.tickets.report_lifecycle_service import REPORT_SHARED_STATUSES
from app.modules.users.models import User

SEVERITY_ORDER = ["Critical", "High", "Medium", "Low", "Normal", "No data"]
_SEVERITY_LABELS = {
    "CRITICAL": "Critical",
    "HIGH": "High",
    "MAJOR": "High",
    "MEDIUM": "Medium",
    "MINOR": "Medium",
    "LOW": "Low",
    "ADVISORY": "Low",
}


class CustomerPortalService:
    def __init__(self, db: Session):
        self.db = db

    def history(self, current_user: User) -> CustomerHistoryResponse:
        items = [
            self._history_item(inspection, ticket, asset, site)
            for inspection, ticket, asset, site in self._shared_inspections(current_user)
        ]
        return CustomerHistoryResponse(items=items, total=len(items))

    def schedule(self, current_user: User) -> CustomerScheduleResponse:
        now = utc_now()
        stmt = self.visit_query(now)
        if self.is_customer(current_user):
            stmt = stmt.where(
                Ticket.site_id.in_(self.visible_site_ids(current_user)),
                Ticket.client_id == Site.client_id,
                Site.is_deleted.is_(False),
                Ticket.status == "SITE_VISIT_SCHEDULED",
            )
        client_ids = self._client_ids(current_user)
        if client_ids is not None:
            if not client_ids:
                return CustomerScheduleResponse(items=[], total=0)
            stmt = stmt.where(Ticket.client_id.in_(client_ids))
        items = self._visit_items(self.db.execute(stmt).all())
        return CustomerScheduleResponse(items=items, total=len(items))

    @staticmethod
    def visit_query(now: datetime):
        return (
            select(Ticket, TicketSchedule, Site)
            .join(TicketSchedule, TicketSchedule.ticket_id == Ticket.id)
            .join(Site, Site.id == Ticket.site_id)
            .where(
                Ticket.is_deleted.is_(False),
                TicketSchedule.is_deleted.is_(False),
                TicketSchedule.scheduled_at >= now,
            )
            .order_by(TicketSchedule.scheduled_at.asc())
        )

    @staticmethod
    def _visit_items(rows) -> list[CustomerVisitItem]:
        return [
            CustomerVisitItem(
                ticket_id=ticket.id,
                ticket_number=ticket.ticket_number,
                title=ticket.title,
                site_name=site.name if site else None,
                status=ticket.status,
                scheduled_at=schedule.scheduled_at,
            )
            for ticket, schedule, site in rows
        ]

    def dashboard_visits(self, site_ids: set[UUID]) -> tuple[list[CustomerVisitItem], int]:
        stmt = self.visit_query(utc_now()).where(
            Ticket.site_id.in_(site_ids),
            Ticket.client_id == Site.client_id,
            Ticket.status == "SITE_VISIT_SCHEDULED",
        )
        total = self.db.scalar(
            select(func.count()).select_from(
                stmt.with_only_columns(TicketSchedule.id).order_by(None).subquery()
            )
        )
        rows = self.db.execute(stmt.order_by(TicketSchedule.id).limit(5)).all()
        return self._visit_items(rows), total

    def dashboard(self, current_user: User) -> CustomerDashboardResponse:
        shared = self._shared_inspections(current_user)  # newest first
        latest: dict[UUID, tuple] = {}
        report_counts: dict[UUID, int] = {}
        for row in shared:
            asset_id = row[2].id
            report_counts[asset_id] = report_counts.get(asset_id, 0) + 1
            latest.setdefault(asset_id, row)

        stmt = (
            select(Asset, Site)
            .join(Site, Site.id == Asset.site_id)
            .where(Asset.is_deleted.is_(False), Site.is_deleted.is_(False))
            .order_by(Site.name.asc(), Asset.name.asc())
        )
        if self.is_customer(current_user):
            stmt = stmt.where(Site.id.in_(self.visible_site_ids(current_user)))
        client_ids = self._client_ids(current_user)
        if client_ids is not None:
            if not client_ids:
                return CustomerDashboardResponse(
                    summary=CustomerDashboardSummary(
                        total_assets=0,
                        severity_counts={label: 0 for label in SEVERITY_ORDER},
                        upcoming_visits=0,
                        shared_reports=0,
                    ),
                    sites=[],
                )
            stmt = stmt.where(Site.client_id.in_(client_ids))
        rows = self.db.execute(stmt).all()

        approval = ApprovalWorkflowService(self.db)
        counts = {label: 0 for label in SEVERITY_ORDER}
        sites: dict[UUID, CustomerDashboardSite] = {}
        for asset, site in rows:
            severity, defect, inspected_at = "No data", None, None
            if asset.id in latest:
                inspection, ticket, asset_row, site_row = latest[asset.id]
                raw = approval._extract_context(inspection)["max_severity"]
                severity = _SEVERITY_LABELS.get(raw.upper(), "Normal") if raw else "Normal"
                findings = self._findings(inspection)
                non_normal = [item for item in findings if item.defect.lower() != "normal"]
                picked = non_normal or findings
                defect = picked[0].defect if picked else None
                inspected_at = self._history_item(inspection, ticket, asset_row, site_row).approved_at
            counts[severity] += 1
            entry = sites.setdefault(
                site.id,
                CustomerDashboardSite(site_id=site.id, site_name=site.name, assets=[]),
            )
            entry.assets.append(CustomerDashboardAsset(
                asset_id=asset.id,
                asset_name=asset.name,
                asset_code=asset.code,
                asset_type=asset.asset_type,
                severity=severity,
                latest_defect=defect,
                last_inspected_at=inspected_at,
                report_count=report_counts.get(asset.id, 0),
            ))

        for site_entry in sites.values():
            site_entry.assets.sort(key=lambda item: SEVERITY_ORDER.index(item.severity))

        return CustomerDashboardResponse(
            summary=CustomerDashboardSummary(
                total_assets=len(rows),
                severity_counts=counts,
                upcoming_visits=self.schedule(current_user).total,
                shared_reports=len(shared),
            ),
            sites=list(sites.values()),
        )

    def asset_findings(self, current_user: User, asset_id: UUID) -> AssetFindingsResponse:
        asset = self.db.get(Asset, asset_id)
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found.")
        site = self.db.get(Site, asset.site_id) if asset.site_id else None
        if self.is_customer(current_user) and (
            asset.is_deleted or asset.site_id not in self.visible_site_ids(current_user)
        ):
            raise HTTPException(status_code=404, detail="Asset not found.")
        client_ids = self._client_ids(current_user)
        if client_ids is not None and (not site or site.client_id not in client_ids):
            raise HTTPException(status_code=404, detail="Asset not found.")

        shared = [
            row for row in self._shared_inspections(current_user)
            if row[0].asset_id == asset_id
        ]
        history: list[AssetFindingItem] = []
        reports: list[CustomerHistoryItem] = []
        for inspection, ticket, asset_row, site_row in shared:
            reports.append(self._history_item(inspection, ticket, asset_row, site_row))
            history.extend(self._findings(inspection))
        history.sort(
            key=lambda item: (
                item.recorded_at.replace(tzinfo=None)
                if item.recorded_at and item.recorded_at.tzinfo
                else item.recorded_at or datetime.min
            ),
            reverse=True,
        )
        # Nameplate values are saved through manufacturer/model references;
        # the legacy string columns may be empty, so fall back to the references.
        site_mfg = asset.site_manufacturer
        model_rec = asset.manufacturer_model
        manufacturer_name = asset.manufacturer or (site_mfg.name if site_mfg else None)
        model_name = asset.model or (model_rec.name if model_rec else None)
        specifications = (
            (model_rec.specifications if model_rec and model_rec.specifications else None)
            or (site_mfg.specifications if site_mfg and site_mfg.specifications else None)
        )
        return AssetFindingsResponse(
            nameplate=AssetNameplate(
                id=asset.id,
                name=asset.name,
                code=asset.code,
                asset_type=asset.asset_type,
                manufacturer=manufacturer_name,
                model=model_name,
                rating=asset.rating,
                voltage=asset.voltage,
                current=asset.current,
                commissioned_date=asset.commissioned_date,
                area=asset.area,
                criticality=asset.criticality,
                site_name=site.name if site else None,
                specifications=specifications,
            ),
            latest_finding=history[0] if history else None,
            history=history,
            reports=reports,
        )

    def create_service_request(
        self,
        current_user: User,
        data: ServiceRequestCreate,
    ) -> ServiceRequestResponse:
        match = next(
            (
                row for row in self._shared_inspections(current_user)
                if row[0].id == data.inspection_id
            ),
            None,
        )
        if match is None:
            raise HTTPException(status_code=404, detail="Report not found.")
        inspection, source_ticket, asset, _site = match
        finding = (data.finding_label or "").strip() or self._finding_label(
            inspection, data.panel_index
        )
        kind = "Re-inspection" if data.request_type == "reinspection" else "Clarification"
        scope = (
            f"Follow-up {kind}.\n"
            f"Source inspection: {inspection.inspection_number}.\n"
            f"Source finding: {finding}.\n"
            f"{data.message.strip()}"
        )
        now = utc_now()
        existing = self.db.scalar(
            select(CustomerServiceRequest).where(
                CustomerServiceRequest.customer_user_id == current_user.id,
                CustomerServiceRequest.source_ticket_id == source_ticket.id,
                CustomerServiceRequest.status.in_(["PENDING", "APPROVED"]),
            )
        )
        if existing:
            raise HTTPException(status_code=409, detail="A follow-up request has already been raised for this ticket.")

        request = CustomerServiceRequest(
            id=generate_uuid(),
            customer_user_id=current_user.id,
            source_inspection_id=inspection.id,
            source_ticket_id=source_ticket.id,
            asset_id=asset.id if asset is not None else inspection.asset_id,
            panel_index=data.panel_index,
            finding_label=finding,
            request_type=data.request_type,
            message=data.message.strip(),
            status="PENDING",
            created_at=now,
            updated_at=now,
        )
        self.db.add(request)
        self.db.flush()
        self._notify_admins_for_request(current_user, request, inspection.inspection_number, finding)
        self.db.commit()
        return ServiceRequestResponse(
            request_id=request.id,
            status="PENDING",
            ticket_id=None,
            ticket_number=None,
        )

    def list_service_requests(self, current_user: User) -> ServiceRequestListResponse:
        rows = list(self.db.scalars(
            select(CustomerServiceRequest)
            .where(CustomerServiceRequest.customer_user_id == current_user.id)
            .order_by(CustomerServiceRequest.created_at.desc())
        ).all())
        items = []
        for request in rows:
            ticket = self.db.get(Ticket, request.ticket_id) if request.ticket_id else None
            items.append(ServiceRequestItem(
                request_id=request.id,
                inspection_id=request.source_inspection_id,
                source_ticket_id=request.source_ticket_id,
                panel_index=request.panel_index,
                finding_label=request.finding_label,
                request_type=request.request_type,
                message=request.message,
                status=request.status,
                ticket_id=request.ticket_id,
                ticket_number=ticket.ticket_number if ticket else None,
                created_at=request.created_at,
            ))
        return ServiceRequestListResponse(items=items, total=len(items))

    def list_admin_service_requests(self, current_user: User) -> ServiceRequestListResponse:
        if not self._is_admin(current_user):
            raise HTTPException(status_code=403, detail="Only administrators can review follow-up requests.")
        rows = list(self.db.scalars(
            select(CustomerServiceRequest)
            .where(CustomerServiceRequest.status == "PENDING")
            .order_by(CustomerServiceRequest.created_at.asc())
        ).all())
        items = [
            ServiceRequestItem(
                request_id=request.id,
                inspection_id=request.source_inspection_id,
                panel_index=request.panel_index,
                finding_label=request.finding_label,
                request_type=request.request_type,
                message=request.message,
                status=request.status,
                ticket_id=None,
                ticket_number=None,
                created_at=request.created_at,
            )
            for request in rows
        ]
        return ServiceRequestListResponse(items=items, total=len(items))

    def approve_service_request(self, current_user: User, request_id: UUID) -> ServiceRequestResponse:
        if not self._is_admin(current_user):
            raise HTTPException(status_code=403, detail="Only administrators can approve follow-up requests.")
        request = self.db.get(CustomerServiceRequest, request_id)
        if not request:
            raise HTTPException(status_code=404, detail="Follow-up request not found.")
        if request.status != "PENDING":
            raise HTTPException(status_code=409, detail="This follow-up request has already been reviewed.")

        source_ticket = self.db.get(Ticket, request.source_ticket_id)
        if not source_ticket:
            raise HTTPException(status_code=404, detail="Source ticket not found.")

        ticket = Ticket(
            id=generate_uuid(),
            ticket_number=self._next_ticket_number(),
            customer_user_id=request.customer_user_id,
            client_id=source_ticket.client_id,
            site_id=source_ticket.site_id,
            title=f"Follow-up: {request.finding_label or 'Inspection finding'}"[:255],
            scope_note=(
                f"Follow-up {('Re-inspection' if request.request_type == 'reinspection' else 'Clarification')}.\n"
                f"Source inspection ID: {request.source_inspection_id}.\n"
                f"Source finding: {request.finding_label or 'Not specified'}.\n"
                f"{request.message}"
            ),
            priority=source_ticket.priority or "Medium",
            due_date=None,
            application_types=source_ticket.application_types,
            camera_profile_id=None,
            assigned_site_engineer_id=None,
            status="DRAFT",
            created_at=utc_now(),
            updated_at=utc_now(),
            is_deleted=False,
        )
        self.db.add(ticket)
        self.db.flush()
        self.db.add(TicketAsset(ticket_id=ticket.id, asset_id=request.asset_id, is_deleted=False))
        now = utc_now()
        request.status = "APPROVED"
        request.ticket_id = ticket.id
        request.reviewed_by_user_id = current_user.id
        request.reviewed_at = now
        request.updated_at = now
        self.db.commit()
        return ServiceRequestResponse(
            request_id=request.id,
            status="APPROVED",
            ticket_id=ticket.id,
            ticket_number=ticket.ticket_number,
        )

    def reject_service_request(self, current_user: User, request_id: UUID, reason: str | None) -> ServiceRequestResponse:
        if not self._is_admin(current_user):
            raise HTTPException(status_code=403, detail="Only administrators can reject follow-up requests.")
        request = self.db.get(CustomerServiceRequest, request_id)
        if not request:
            raise HTTPException(status_code=404, detail="Follow-up request not found.")
        if request.status != "PENDING":
            raise HTTPException(status_code=409, detail="This follow-up request has already been reviewed.")
        now = utc_now()
        request.status = "REJECTED"
        request.reviewed_by_user_id = current_user.id
        request.reviewed_at = now
        request.review_reason = (reason or "").strip() or None
        request.updated_at = now
        self.db.commit()
        return ServiceRequestResponse(request_id=request.id, status="REJECTED")

    @staticmethod
    def shared_inspection_query():
        return (
            select(Inspection, Ticket, Asset, Site)
            .join(Ticket, Ticket.id == Inspection.ticket_id)
            .join(Asset, Asset.id == Inspection.asset_id)
            .join(Site, Site.id == Ticket.site_id)
            .where(
                Inspection.status == "APPROVED",
                Inspection.is_deleted.is_(False),
                Ticket.is_deleted.is_(False),
                Ticket.status.in_(REPORT_SHARED_STATUSES),
                Ticket.client_id == Site.client_id,
                Asset.site_id == Site.id,
                Asset.is_deleted.is_(False),
                Site.is_deleted.is_(False),
            )
        )

    def dashboard_history(self, site_ids: set[UUID]) -> list[CustomerHistoryItem]:
        shared = self.shared_inspection_query().where(Ticket.site_id.in_(site_ids))
        # MySQL can include selected report JSON in its sort buffer, even with LIMIT.
        recent_ids = self.db.scalars(
            shared.with_only_columns(Inspection.id)
            .order_by(Inspection.created_at.desc(), Inspection.id.desc())
            .limit(5)
        ).all()
        if not recent_ids:
            return []

        # Recheck sharing and site scope and keep the wide rows out of SQL sorting.
        rows = self.db.execute(shared.where(Inspection.id.in_(recent_ids))).all()
        by_id = {row[0].id: row for row in rows}
        return [
            self._history_item(*by_id[inspection_id])
            for inspection_id in recent_ids
            if inspection_id in by_id
        ]

    def _shared_inspections(self, current_user: User):
        stmt = self.shared_inspection_query()
        if self.is_customer(current_user):
            stmt = stmt.where(Ticket.site_id.in_(self.visible_site_ids(current_user)))
        client_ids = self._client_ids(current_user)
        if client_ids is not None:
            if not client_ids:
                return []
            stmt = stmt.where(Ticket.client_id.in_(client_ids))
        rows = self.db.execute(stmt).all()
        return sorted(
            rows,
            key=lambda row: row[0].updated_at or row[0].created_at,
            reverse=True,
        )

    def is_customer(self, current_user: User) -> bool:
        role = self.db.get(Role, current_user.role_id) if current_user.role_id else None
        return bool(role and not role.is_deleted and normalize_name(role.name) == "CUSTOMER")

    def visible_site_ids(self, current_user: User) -> set[UUID]:
        # An unassigned customer must never get an unrestricted portfolio.
        if is_data_unrestricted(self.db, current_user):
            return set()
        return {
            site_id
            for client_id in allowed_client_ids(self.db, current_user)
            for site_id in allowed_site_ids(self.db, current_user, client_id)
        }

    def _client_ids(self, current_user: User) -> set[UUID] | None:
        if is_data_unrestricted(self.db, current_user):
            return None
        return allowed_client_ids(self.db, current_user)

    def _history_item(self, inspection, ticket, asset, site) -> CustomerHistoryItem:
        findings = self._findings(inspection)
        summary = findings[0].defect if findings else None
        approved_at = None
        raw = (inspection.report_details or {}).get("approved_at")
        if raw:
            try:
                approved_at = datetime.fromisoformat(str(raw))
            except ValueError:
                approved_at = None
        return CustomerHistoryItem(
            inspection_id=inspection.id,
            inspection_number=inspection.inspection_number,
            ticket_id=ticket.id,
            ticket_number=ticket.ticket_number,
            asset_id=asset.id,
            asset_name=asset.name,
            asset_code=asset.code,
            site_name=site.name if site else None,
            application_type=inspection.application_type,
            approved_at=approved_at,
            finding_summary=summary,
        )

    def _findings(self, inspection: Inspection) -> list[AssetFindingItem]:
        details = inspection.report_details or {}
        recorded = None
        raw = details.get("approved_at")
        if raw:
            try:
                recorded = datetime.fromisoformat(str(raw))
            except ValueError:
                recorded = None
        reviews = {
            int(row["panel_index"]): row
            for row in (details.get("findings_review") or [])
            if isinstance(row, dict) and row.get("panel_index") is not None
        }
        items = []
        for panel in details.get("panels") or []:
            if not isinstance(panel, dict):
                continue
            index = int(panel.get("panel_index") or 0)
            review = reviews.get(index, {})
            defect_key = (
                review.get("override_defect_class")
                or panel.get("defect_class")
                or "Unclassified"
            )
            defect = str(defect_key).replace("_", " ").title()
            selection = review.get("recommendation_selection") or {}
            recommendation = (
                review.get("engineer_recommendation_text")
                or selection.get("resolved_text")
            )
            if not isinstance(recommendation, str):
                recommendation = panel.get("recommended_action") or panel.get("recommendation")
            items.append(AssetFindingItem(
                inspection_id=inspection.id,
                inspection_number=inspection.inspection_number,
                recorded_at=recorded,
                panel_index=index,
                defect=defect,
                confidence=panel.get("confidence"),
                min_temp=panel.get("min_temp"),
                avg_temp=panel.get("avg_temp"),
                max_temp=panel.get("max_temp"),
                delta_t=(
                    panel["delta_t"] if panel.get("delta_t") is not None
                    else (panel.get("thermal_classification") or {}).get("delta_t")
                ),
                recommendation=recommendation if isinstance(recommendation, str) else None,
            ))
        return items

    def _finding_label(self, inspection: Inspection, panel_index: int | None) -> str:
        findings = self._findings(inspection)
        if panel_index is not None:
            match = next((item for item in findings if item.panel_index == panel_index), None)
            if match:
                return f"Panel {match.panel_index + 1} — {match.defect}"
        if findings:
            first = findings[0]
            return f"Panel {first.panel_index + 1} — {first.defect}"
        return inspection.inspection_number

    def _next_ticket_number(self) -> str:
        from sqlalchemy import Integer, cast

        max_number = self.db.scalar(
            select(func.max(cast(func.substring(Ticket.ticket_number, 5), Integer))).where(
                Ticket.ticket_number.op("REGEXP")(r"^TKT-[0-9]+$")
            )
        )
        return f"TKT-{(max_number or 0) + 1:05d}"

    def _is_admin(self, current_user: User) -> bool:
        role = self.db.get(Role, current_user.role_id) if current_user.role_id else None
        return bool(role and role.name.strip().upper() in {"ADMIN", "ADMINISTRATOR", "SUPER_ADMIN"})

    def _notify_admins_for_request(self, current_user: User, request: CustomerServiceRequest, inspection_number: str, finding: str) -> None:
        admins = self.db.scalars(
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(
                User.is_deleted.is_(False),
                User.is_active.is_(True),
                Role.is_deleted.is_(False),
                func.upper(Role.name).in_(["ADMIN", "ADMINISTRATOR", "SUPER_ADMIN"]),
            )
        ).all()
        for admin in admins:
            NotificationService.create_in_transaction(
                self.db,
                recipient_user_id=admin.id,
                actor_user_id=current_user.id,
                ticket_id=None,
                notification_type="SERVICE_REQUEST",
                title="New follow-up request awaiting approval",
                message=(
                    f"Customer requested a follow-up for {inspection_number} "
                    f"and {finding}. Approve to create a new Draft ticket."
                ),
                metadata_json={
                    "service_request_id": str(request.id),
                    "inspection_number": inspection_number,
                    "finding": finding,
                },
            )

    def _notify_admins(self, current_user: User, ticket: Ticket, inspection_number: str, finding: str) -> None:
        admins = self.db.scalars(
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(
                User.is_deleted.is_(False),
                User.is_active.is_(True),
                Role.is_deleted.is_(False),
                func.upper(Role.name).in_(["ADMIN", "ADMINISTRATOR", "SUPER_ADMIN"]),
            )
        ).all()
        for admin in admins:
            NotificationService.create_in_transaction(
                self.db,
                recipient_user_id=admin.id,
                actor_user_id=current_user.id,
                ticket_id=ticket.id,
                notification_type="SERVICE_REQUEST",
                title="New follow-up request",
                message=(
                    f"{ticket.ticket_number} was raised from {inspection_number} "
                    f"for {finding}."
                ),
                metadata_json={"ticket_number": ticket.ticket_number},
            )
