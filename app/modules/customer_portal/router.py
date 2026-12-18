from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.customer_portal.dashboard_schemas import (
    CustomerDashboardResponse as CustomerSiteHealthDashboardResponse,
)
from app.modules.customer_portal.dashboard_service import CustomerDashboardService
from app.modules.customer_portal.schemas import (
    AssetFindingsResponse,
    CustomerDashboardResponse,
    CustomerHistoryResponse,
    ServiceRequestDecision,
    ServiceRequestListResponse,
    CustomerScheduleResponse,
    ServiceRequestCreate,
    ServiceRequestResponse,
)
from app.modules.customer_portal.service import CustomerPortalService
from app.modules.users.models import User

router = APIRouter(prefix="/api/customer", tags=["Customer portal"])


@router.get(
    "/dashboard/site-health",
    response_model=CustomerSiteHealthDashboardResponse,
    summary="DASH-04: Customer site health, shared inspections, and upcoming visits",
    responses={403: {"description": "Customer dashboard access required"}},
)
def customer_site_health_dashboard(
    response: Response,
    current_user: User = Depends(require_permission("DASHBOARD_VIEW")),
    db: Session = Depends(get_db),
) -> CustomerSiteHealthDashboardResponse:
    response.headers["Cache-Control"] = "private, no-store"
    return CustomerDashboardService(db).summary(current_user)


@router.get(
    "/history",
    response_model=CustomerHistoryResponse,
    summary="Past inspections with links to the shared report",
)
def customer_history(
    current_user: User = Depends(require_permission("CUSTOMER_HISTORY_VIEW")),
    db: Session = Depends(get_db),
):
    return CustomerPortalService(db).history(current_user)


@router.get(
    "/dashboard",
    response_model=CustomerDashboardResponse,
    summary="Site-wise asset health with summary counts",
)
def customer_dashboard(
    current_user: User = Depends(require_permission("CUSTOMER_DASHBOARD_VIEW")),
    db: Session = Depends(get_db),
):
    return CustomerPortalService(db).dashboard(current_user)


@router.get(
    "/schedule",
    response_model=CustomerScheduleResponse,
    summary="Upcoming visits from scheduled tickets",
)
def customer_schedule(
    current_user: User = Depends(require_permission("CUSTOMER_SCHEDULE_VIEW")),
    db: Session = Depends(get_db),
):
    return CustomerPortalService(db).schedule(current_user)


@router.get(
    "/assets/{asset_id}/findings",
    response_model=AssetFindingsResponse,
    summary="Asset nameplate, latest finding, history, and linked reports",
)
def customer_asset_findings(
    asset_id: UUID,
    current_user: User = Depends(require_permission("CUSTOMER_ASSET_FINDINGS_VIEW")),
    db: Session = Depends(get_db),
):
    return CustomerPortalService(db).asset_findings(current_user, asset_id)


@router.post(
    "/service-requests",
    response_model=ServiceRequestResponse,
    status_code=201,
    summary="Create a draft follow-up ticket linked to a finding",
)
def create_service_request(
    body: ServiceRequestCreate,
    current_user: User = Depends(require_permission("CUSTOMER_SERVICE_REQUEST_CREATE")),
    db: Session = Depends(get_db),
):
    return CustomerPortalService(db).create_service_request(current_user, body)


@router.get(
    "/service-requests",
    response_model=ServiceRequestListResponse,
    summary="List follow-up requests raised by the logged-in customer",
)
def list_service_requests(
    current_user: User = Depends(require_permission("CUSTOMER_SERVICE_REQUEST_CREATE")),
    db: Session = Depends(get_db),
):
    return CustomerPortalService(db).list_service_requests(current_user)


@router.get(
    "/admin/service-requests",
    response_model=ServiceRequestListResponse,
    summary="List pending customer follow-up requests for Admin review",
)
def list_admin_service_requests(
    current_user: User = Depends(require_permission("TICKETS_VIEW_ALL")),
    db: Session = Depends(get_db),
):
    return CustomerPortalService(db).list_admin_service_requests(current_user)


@router.post(
    "/admin/service-requests/{request_id}/approve",
    response_model=ServiceRequestResponse,
)
def approve_service_request(
    request_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("TICKETS_CREATE")),
):
    return CustomerPortalService(db).approve_service_request(current_user, request_id)


@router.post(
    "/admin/service-requests/{request_id}/reject",
    response_model=ServiceRequestResponse,
)
def reject_service_request(
    request_id: UUID,
    body: ServiceRequestDecision,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("TICKETS_CREATE")),
):
    return CustomerPortalService(db).reject_service_request(current_user, request_id, body.reason)
