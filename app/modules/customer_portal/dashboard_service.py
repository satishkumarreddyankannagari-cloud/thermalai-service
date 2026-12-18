from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.access import has_permission
from app.modules.assets.models import Asset
from app.modules.clients.models import Client
from app.modules.inspections.findings_export import approved_finding_severities
from app.modules.inspections.models import Inspection, InspectionReportVersion
from app.modules.inspections.service import InspectionService
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket
from app.modules.users.models import User

from .dashboard_health import SEVERITIES, Severity, report_severity, worst_severity
from .dashboard_schemas import CustomerDashboardResponse, CustomerSiteHealth, DashboardAsset
from .service import CustomerPortalService


class CustomerDashboardService:
    def __init__(self, db: Session):
        self.db = db
        self.portal = CustomerPortalService(db)

    def summary(self, user: User) -> CustomerDashboardResponse:
        if not self.portal.is_customer(user):
            raise HTTPException(status_code=403, detail="Customer access is required.")

        visible_sites = self.portal.visible_site_ids(user)
        sites = self.db.scalars(
            select(Site).join(Client, Client.id == Site.client_id)
            .where(Site.id.in_(visible_sites), Site.is_deleted.is_(False), Client.is_deleted.is_(False))
            .order_by(Site.name, Site.id)
        ).all() if visible_sites else []
        site_ids = {site.id for site in sites}
        can_read_history = has_permission(self.db, user, "CUSTOMER_HISTORY_VIEW")
        can_download = can_read_history and has_permission(self.db, user, "INSPECTIONS_CUSTOMER_DOWNLOAD_VIEW")
        if not site_ids:
            return CustomerDashboardResponse(
                sites=[], recent_inspections=[], recent_inspections_total=0,
                upcoming_visits=[], upcoming_visits_total=0,
                can_download_reports=can_download,
            )

        assets = self.db.execute(
            select(Asset.id, Asset.site_id, Asset.name, Asset.code)
            .where(Asset.site_id.in_(site_ids), Asset.is_deleted.is_(False), Asset.is_active.is_(True))
            .order_by(Asset.name, Asset.code, Asset.id)
        ).all()
        recent = (
            self.portal.dashboard_history(site_ids) if can_read_history else []
        )
        history_total = (
            self.db.scalar(
                select(func.count()).select_from(
                    self.portal.shared_inspection_query()
                    .where(Ticket.site_id.in_(site_ids))
                    .with_only_columns(Inspection.id)
                    .subquery()
                )
            ) if can_read_history else 0
        )
        visits, visits_total = (
            self.portal.dashboard_visits(site_ids)
            if has_permission(self.db, user, "CUSTOMER_SCHEDULE_VIEW") else ([], 0)
        )
        health = self._asset_health(site_ids)
        summaries = {
            site.id: CustomerSiteHealth(
                site_id=site.id, site_name=site.name, site_code=site.code,
                latitude=site.latitude, longitude=site.longitude,
                counts=dict.fromkeys(SEVERITIES, 0), unassessed=0, total_assets=0,
                worst_open_severity=None,
            ) for site in sites
        }
        for asset_id, site_id, name, code in assets:
            summary = summaries[site_id]
            summary.total_assets += 1
            severity = health.get(asset_id)
            summary.assets.append(DashboardAsset(asset_id=asset_id, name=name, code=code, severity=severity))
            if severity is None:
                summary.unassessed += 1
            else:
                summary.counts[severity] += 1
                summary.worst_open_severity = worst_severity((summary.worst_open_severity, severity))
        return CustomerDashboardResponse(
            sites=list(summaries.values()), recent_inspections=recent,
            recent_inspections_total=history_total, upcoming_visits=visits,
            upcoming_visits_total=visits_total,
            can_download_reports=can_download,
        )

    def _asset_health(self, site_ids: set[UUID]) -> dict[UUID, Severity | None]:
        inspections = self.portal.shared_inspection_query().where(
            Ticket.site_id.in_(site_ids), Asset.is_active.is_(True),
        )
        # Latest shared inspection per asset and application. Do not pull older report JSON
        # into memory or use an edited timestamp to reorder historical inspection cycles.
        latest = inspections.with_only_columns(
            Inspection.id.label("inspection_id"),
            func.row_number().over(
                partition_by=(Inspection.asset_id, Inspection.application_type),
                order_by=(Inspection.created_at.desc(), Inspection.id.desc()),
            ).label("cycle_rank"),
        ).subquery()
        snapshot = (
            select(InspectionReportVersion.id)
            .where(
                InspectionReportVersion.inspection_id == Inspection.id,
                InspectionReportVersion.version_status == "APPROVED",
            )
            .order_by(InspectionReportVersion.reviewed_at.desc(), InspectionReportVersion.version_number.desc())
            .limit(1)
            .correlate(Inspection)
            .scalar_subquery()
        )
        rows = self.db.execute(
            select(Inspection.asset_id, Inspection.inspection_number, Inspection.report_details,
                   InspectionReportVersion.report_details.label("approved_details"))
            .join(latest, latest.c.inspection_id == Inspection.id)
            .outerjoin(InspectionReportVersion, InspectionReportVersion.id == snapshot)
            .where(latest.c.cycle_rank == 1)
        ).all()
        if not rows:
            return {}
        service = InspectionService(self.db)
        severity_defaults = service.finding_severity_defaults()
        health = {}
        for asset_id, number, details, approved in rows:
            severity = report_severity(approved_finding_severities(
                approved if approved is not None else details,
                inspection_number=number, asset_id=asset_id, severity_defaults=severity_defaults,
            ))
            health[asset_id] = worst_severity((health.get(asset_id), severity))
        return health
