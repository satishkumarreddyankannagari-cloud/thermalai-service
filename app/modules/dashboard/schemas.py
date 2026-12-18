from datetime import date as Date
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class Count(BaseModel):
    label: str
    count: int

class StatusCount(Count):
    group: str

class TrendPoint(BaseModel):
    date: Date
    count: int

class HeatRow(BaseModel):
    client_id: UUID
    client_name: str
    total: int
    cells: list[Count]

class ContractValue(BaseModel):
    currency: str
    annual_value: str
    count: int

class Summary(BaseModel):
    model_config = ConfigDict(validate_assignment=True)
    generated_at: datetime
    days: int
    restricted_scope: bool
    total_customers: int | None = None
    active_tickets: int | None = None
    closed_tickets: int | None = None
    other_terminal_tickets: int | None = None
    overdue_tickets: int | None = None
    pending_approvals: int | None = None
    total_assets: int | None = None
    critical_findings: int | None = None
    statuses: list[StatusCount] | None = None
    trend: list[TrendPoint] | None = None
    conditions: list[Count] | None = None
    heatmap: list[HeatRow] | None = None
    heatmap_customer_count: int | None = None
    heatmap_page: int = 1
    heatmap_page_size: int = 12
    contract_values: list[ContractValue] | None = None

class DetailRow(BaseModel):
    id: UUID
    name: str
    reference: str | None = None
    customer: str | None = None
    status: str | None = None
    date: Date | None = None
    equipment: str | None = None
    ticket_id: UUID | None = None
    inspection_id: UUID | None = None
    panel_index: int | None = None
    severity: str | None = None

class DetailPage(BaseModel):
    items: list[DetailRow]
    total: int
    page: int
    page_size: int


class SiteRiskRow(BaseModel):
    client_id: UUID
    client_name: str
    site_id: UUID
    site_name: str
    total: int
    cells: list[Count]

class SiteRiskCustomer(BaseModel):
    client_id: UUID
    client_name: str

class SiteRiskSummary(BaseModel):
    """ST-130: open reviewed findings per site and severity (riskiest first)."""
    generated_at: datetime
    restricted_scope: bool
    severities: list[str]
    totals: list[Count]
    total_findings: int
    total_sites: int
    customers: list[SiteRiskCustomer]
    rows: list[SiteRiskRow]
    page: int
    page_size: int


class FindingDetail(BaseModel):
    inspection_id: UUID
    inspection_number: str
    ticket_id: UUID
    ticket_number: str
    ticket_status: str
    customer: str
    equipment: str
    application_type: str
    panel_index: int
    is_image_level: bool
    finding_name: str
    ai_failure_mode: str | None = None
    effective_failure_mode: str
    severity: str
    severity_source: str
    review_decision: str
    review_note: str | None = None
    recommendation_title: str | None = None
    recommendation_text: str | None = None
    thermal_preview: str | None = None
    optical_preview: str | None = None



# ---- Site Engineer dashboard (/api/dashboard/engineer) ----

class EngineerUploadItem(BaseModel):
    ticket_id: UUID
    ticket_number: str
    ticket_title: str
    site_name: str | None = None
    waiting: int | None = None        # PENDING inspections; None = not started
    is_recapture: bool = False

class EngineerReworkItem(BaseModel):
    inspection_id: UUID
    inspection_number: str
    ticket_id: UUID
    ticket_number: str
    site_name: str | None = None
    asset_name: str | None = None
    rejection_remarks: str | None = None
    rejected_at: datetime | None = None

class EngineerUploadList(BaseModel):
    total: int
    items: list[EngineerUploadItem]

class EngineerReworkList(BaseModel):
    total: int
    items: list[EngineerReworkItem]

class EngineerFirstPass(BaseModel):
    approved: int
    reviewed: int
    rate: float | None = None         # None when reviewed == 0 -> UI shows "—"

class EngineerTicketCounts(BaseModel):
    awaiting_acceptance: int
    accepted: int
    closed: int
    pending_uploads: EngineerUploadList
    awaiting_rework: EngineerReworkList
    first_pass: EngineerFirstPass

class EngineerVisitCounts(BaseModel):
    today: int
    this_week: int

class EngineerSummary(BaseModel):
    work: EngineerTicketCounts | None = None    # None without MY_TICKETS_VIEW
    visits: EngineerVisitCounts | None = None   # None without TICKETS_SCHEDULE_VIEW

class EngineerQueueItem(BaseModel):
    id: UUID
    ticket_number: str
    title: str
    site_name: str | None = None
    status: str

class EngineerQueuePage(BaseModel):
    items: list[EngineerQueueItem]
    total: int
    page: int
    page_size: int
