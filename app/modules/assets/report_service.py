from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.assets.models import Asset
from app.modules.assets.schemas import (
    AssetReportFinding,
    AssetReportItem,
    AssetReportListResponse,
)
from app.modules.assets.service import AssetService
from app.modules.inspections.models import Inspection
from app.modules.inspections.service import InspectionService
from app.modules.tickets.models import Ticket
from app.modules.users.models import User

INSPECTION_STATUS = "APPROVED"
REJECTED_DECISION = "rejected"


class AssetReportService:
    """Approved inspection reports of one asset."""

    def __init__(self, db: Session):
        self.db = db
        self.asset_service = AssetService(db)
        self.inspection_service = InspectionService(db)

    def list_reports(
        self,
        site_id: UUID,
        asset_id: UUID,
        current_user: User,
    ) -> AssetReportListResponse:
        # current_user is required: _validate_site skips the scope check without it.
        self.asset_service._validate_site(site_id, current_user=current_user)
        asset = self.asset_service._get_owned_asset(site_id, asset_id)

        # Sort ids only: sorting full rows with large JSON columns
        # overflows MySQL's sort buffer (error 1038).
        ids_statement = (
            select(Inspection.id)
            .where(
                Inspection.asset_id == asset.id,
                Inspection.status == INSPECTION_STATUS,
                Inspection.is_deleted.is_(False),
            )
            .order_by(
                func.coalesce(Inspection.updated_at, Inspection.created_at).desc()
            )
        )
        # None means staff (no extra rule); customers only see shared reports.
        visible = self.inspection_service._customer_visible_ticket_ids(current_user)
        is_customer = visible is not None
        if is_customer:
            ids_statement = ids_statement.where(Inspection.ticket_id.in_(visible))
        ordered_ids = list(self.db.scalars(ids_statement).all())

        rows = self.db.execute(
            select(Inspection, Ticket.ticket_number)
            .join(Ticket, Ticket.id == Inspection.ticket_id)
            .where(Inspection.id.in_(ordered_ids))
        ).all()
        by_id = {inspection.id: (inspection, number) for inspection, number in rows}

        # Loaded once per request: label and default severity of each defect class.
        defect_config = self.inspection_service._load_defect_config()
        items = [
            self._to_item(
                asset,
                *by_id[inspection_id],
                defect_config=defect_config,
                hide_rejected=is_customer,
            )
            for inspection_id in ordered_ids
        ]
        return AssetReportListResponse(reports=items, total=len(items))

    @staticmethod
    def _to_item(
        asset: Asset,
        inspection: Inspection,
        ticket_number: str | None,
        *,
        defect_config: dict,
        hide_rejected: bool,
    ) -> AssetReportItem:
        details = inspection.report_details or {}
        return AssetReportItem(
            id=inspection.id,
            inspection_number=inspection.inspection_number,
            ticket_id=inspection.ticket_id,
            ticket_number=ticket_number,
            asset_id=asset.id,
            asset_name=asset.name,
            asset_code=asset.code,
            application_type=inspection.application_type,
            status=inspection.status,
            engineer_name=details.get("engineer_name") or details.get("submitted_by"),
            reviewed_at=_parse_datetime(details.get("approved_at")),
            findings=_findings(details, defect_config, hide_rejected=hide_rejected),
        )


def _findings(
    details: dict, defect_config: dict, *, hide_rejected: bool
) -> list[AssetReportFinding]:
    """Report panels with the engineer's review applied. Light: no images, no queries."""
    reviews = {
        int(row["panel_index"]): row
        for row in details.get("findings_review") or []
        if isinstance(row, dict) and row.get("panel_index") is not None
    }
    panels = [p for p in details.get("panels") or [] if isinstance(p, dict)]
    classification = details.get("image_classification")
    if (
        not panels
        and isinstance(classification, dict)
        and classification.get("defect_class")
    ):
        # No panels: one whole-image finding, as on the review screen.
        panels = [{**classification, "panel_index": 0}]

    findings = []
    for panel in panels:
        index = int(panel.get("panel_index", 0))
        review = reviews.get(index, {})
        decision = review.get("review_decision")
        if hide_rejected and decision == REJECTED_DECISION:
            continue
        key = (
            review.get("override_defect_class") or panel.get("defect_class") or ""
        ).strip().lower()
        selection = review.get("recommendation_selection")
        selection = selection if isinstance(selection, dict) else {}
        config = defect_config.get(key, {})
        findings.append(
            AssetReportFinding(
                panel_index=index,
                failure_mode=selection.get("failure_mode_label")
                or config.get("label")
                or key
                or None,
                severity=review.get("override_severity")
                or selection.get("severity")
                or config.get("severity")
                or None,
                max_temp=panel.get("max_temp"),
                review_decision=decision,
                recommendation=selection.get("resolved_text") or selection.get("title"),
            )
        )
    return findings


def _parse_datetime(value: object) -> datetime | None:
    # approved_at is stored as an ISO string inside report_details.
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
