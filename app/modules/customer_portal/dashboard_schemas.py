from uuid import UUID

from pydantic import BaseModel, Field

from .dashboard_health import Severity
from .schemas import CustomerHistoryItem, CustomerVisitItem


class DashboardAsset(BaseModel):
    asset_id: UUID
    name: str
    code: str
    severity: Severity | None


class CustomerSiteHealth(BaseModel):
    site_id: UUID
    site_name: str
    site_code: str
    latitude: float | None
    longitude: float | None
    assets: list[DashboardAsset] = Field(default_factory=list)
    counts: dict[Severity, int]
    unassessed: int = Field(ge=0)
    total_assets: int = Field(ge=0)
    worst_open_severity: Severity | None


class CustomerDashboardResponse(BaseModel):
    sites: list[CustomerSiteHealth]
    recent_inspections: list[CustomerHistoryItem]
    recent_inspections_total: int = Field(ge=0)
    upcoming_visits: list[CustomerVisitItem]
    upcoming_visits_total: int = Field(ge=0)
    can_download_reports: bool
