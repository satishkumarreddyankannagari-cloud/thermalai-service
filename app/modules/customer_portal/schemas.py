from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class CustomerHistoryItem(BaseModel):
    inspection_id: UUID
    inspection_number: str
    ticket_id: UUID
    ticket_number: str | None = None
    asset_id: UUID
    asset_name: str | None = None
    asset_code: str | None = None
    site_name: str | None = None
    application_type: str
    approved_at: datetime | None = None
    finding_summary: str | None = None


class CustomerHistoryResponse(BaseModel):
    items: list[CustomerHistoryItem]
    total: int


class CustomerVisitItem(BaseModel):
    ticket_id: UUID
    ticket_number: str
    title: str
    site_name: str | None = None
    status: str
    scheduled_at: datetime


class CustomerScheduleResponse(BaseModel):
    items: list[CustomerVisitItem]
    total: int


class CustomerDashboardAsset(BaseModel):
    asset_id: UUID
    asset_name: str
    asset_code: str
    asset_type: str | None = None
    severity: Literal["Critical", "High", "Medium", "Low", "Normal", "No data"]
    latest_defect: str | None = None
    last_inspected_at: datetime | None = None
    report_count: int = 0


class CustomerDashboardSite(BaseModel):
    site_id: UUID
    site_name: str
    assets: list[CustomerDashboardAsset]


class CustomerDashboardSummary(BaseModel):
    total_assets: int
    severity_counts: dict[str, int]
    upcoming_visits: int
    shared_reports: int


class CustomerDashboardResponse(BaseModel):
    summary: CustomerDashboardSummary
    sites: list[CustomerDashboardSite]


class AssetNameplate(BaseModel):
    id: UUID
    name: str
    code: str
    asset_type: str
    manufacturer: str | None = None
    model: str | None = None
    rating: str | None = None
    voltage: str | None = None
    current: str | None = None
    commissioned_date: date | None = None
    area: str | None = None
    criticality: str | None = None
    site_name: str | None = None
    specifications: dict | None = None


class AssetFindingItem(BaseModel):
    inspection_id: UUID
    inspection_number: str
    recorded_at: datetime | None = None
    panel_index: int
    defect: str
    confidence: float | None = None
    min_temp: float | None = None
    avg_temp: float | None = None
    max_temp: float | None = None
    delta_t: float | None = None
    recommendation: str | None = None


class AssetFindingsResponse(BaseModel):
    nameplate: AssetNameplate
    latest_finding: AssetFindingItem | None = None
    history: list[AssetFindingItem]
    reports: list[CustomerHistoryItem]


class ServiceRequestCreate(BaseModel):
    inspection_id: UUID
    panel_index: int | None = None
    finding_label: str | None = None
    request_type: Literal["reinspection", "clarification"]
    message: str = Field(..., min_length=5, max_length=2000)


class ServiceRequestResponse(BaseModel):
    request_id: UUID
    status: str
    ticket_id: UUID | None = None
    ticket_number: str | None = None


class ServiceRequestItem(BaseModel):
    request_id: UUID
    inspection_id: UUID
    source_ticket_id: UUID | None = None
    panel_index: int | None = None
    finding_label: str | None = None
    request_type: Literal["reinspection", "clarification"]
    message: str
    status: str
    ticket_id: UUID | None = None
    ticket_number: str | None = None
    created_at: datetime


class ServiceRequestListResponse(BaseModel):
    items: list[ServiceRequestItem]
    total: int


class ServiceRequestDecision(BaseModel):
    reason: str | None = Field(default=None, max_length=2000)
