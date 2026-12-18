import re
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)
from app.modules.inspections.thermal_report_data import public_thermal_view


# Tickets list

class AssetInfo(BaseModel):
    id: UUID
    name: str
    code: str | None = None


class TicketForInspectionResponse(BaseModel):
    id: UUID
    ticket_number: str
    title: str
    priority: str
    status: str
    client_id: UUID
    client_name: str | None = None
    site_id: UUID
    site_name: str | None = None
    due_date: date | None = None
    application_types: list[str] | None = None
    assigned_site_engineer_id: UUID | None = None
    assigned_site_engineer_name: str | None = None
    assets: list[AssetInfo] = []
    inspection_id: UUID | None = None
    inspection_number: str | None = None
    inspection_status: str | None = None
    created_at: datetime
    updated_at: datetime | None = None


class InspectionTicketPageResponse(BaseModel):
    items: list[TicketForInspectionResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
    normal_count: int
    draft_count: int


# Inspection response

class CaptureContext(BaseModel):
    pin_id: UUID | None = None
    pin_name: str | None = None
    component_id: UUID | None = None
    component_name: str | None = None
    component_label: str | None = None
    pair_id: UUID
    role: Literal["flir", "optical"]
    ambient_c: float | None = None
    load_percent: float | None = None
    current_a: float | None = None


class InspectionImageResponse(BaseModel):
    capture_context: CaptureContext | None = None
    id: UUID
    file_name: str
    mime_type: str | None = None
    file_size: int
    storage_url: str
    uploaded_by: UUID
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ReportDisplayRow(BaseModel):
    label: str
    value: str


class CameraCalibrationSection(BaseModel):
    """Camera and calibration values taken from the image and the matched profile."""
    manufacturer: str | None = None
    model: str | None = None
    resolution: str | None = None
    emissivity: float | None = None
    emissivity_source: str | None = None
    accuracy: str | None = None
    supported_format: str | None = None
    profile_name: str | None = None
    calibration_note: str


class AmbientConditionsSection(BaseModel):
    ambient_temperature_c: float | None = None
    reflected_temperature_c: float | None = None
    humidity_percent: float | None = None
    distance_m: float | None = None
    wind_speed: str | None = None
    captured_at: str | None = None


class StandardProfileItem(BaseModel):
    """One clause from the report template actually linked to the inspection."""
    profile_name: str
    clause: str


class InspectorCompetenceSection(BaseModel):
    inspector_name: str | None = None
    certification_name: str | None = None
    certification_level: str | None = None
    issuing_organization: str | None = None
    certificate_number: str | None = None
    expiry_date: str | None = None
    equipment_expertise: str | None = None
    years_of_experience: str | None = None
    electrical_authorization: str | None = None
    verification_status: str
    eligible: bool = False
    application_types: list[str] = []
    statement: str


class ReportExclusionItem(BaseModel):
    kind: str
    source: str
    reason: str
    rejected_by: str | None = None
    rejected_at: str | None = None
    rejection_type: str | None = None
    panel_index: int | None = None


class ReportAutoSections(BaseModel):
    camera_calibration: CameraCalibrationSection
    ambient_conditions: AmbientConditionsSection
    standards_profiles: list[StandardProfileItem] = []
    inspector_competence: InspectorCompetenceSection
    exclusions: list[ReportExclusionItem] = []
    methodology_rows: list[ReportDisplayRow] = []
    competence_rows: list[ReportDisplayRow] = []
    exclusion_lines: list[str] = []


class SeverityProfileAssignmentRequest(BaseModel):
    profile_id: UUID

    # Reject attempts to submit a snapshot, actor, or timestamp.
    model_config = ConfigDict(extra="forbid")

class InspectionStandardsApproval(BaseModel):
    version_id: UUID
    version_number: int
    profile_name: str
    standard_identifier: str
    standard_edition: str
    standard_locator: str | None = None
    effective_from: date

class EligibleSeverityProfileResponse(BaseModel):
    id: UUID
    name: str
    standards_approval: InspectionStandardsApproval | None = None


class SeverityProfileAssignmentSummary(BaseModel):
    severity_profile_id: UUID | None = None
    severity_profile_name: str | None = None
    severity_profile_assigned_at: datetime | None = None
    severity_profile_assigned_by: UUID | None = None
    standards_approval: InspectionStandardsApproval | None = None
    model_config = ConfigDict(from_attributes=True)


class InspectionResponse(SeverityProfileAssignmentSummary):
    id: UUID
    inspection_number: str
    ticket_id: UUID
    ticket_number: str | None = None
    ticket_title: str | None = None
    asset_id: UUID
    asset_name: str | None = None
    asset_code: str | None = None
    application_type: str
    status: str
    severity_profile_assignment_locked: bool
    report_details: dict[str, Any] | None = None
    report_template_id: UUID | None = None
    auto_sections: ReportAutoSections | None = None
    images: list[InspectionImageResponse] = []
    created_at: datetime
    updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)
    @field_serializer("report_details")
    def serialize_report_details(self, value):
        return public_thermal_view(value)


class InspectionSummaryResponse(SeverityProfileAssignmentSummary):
    id: UUID
    inspection_number: str
    ticket_id: UUID
    ticket_number: str | None = None
    ticket_title: str | None = None
    client_name: str | None = None
    site_name: str | None = None
    asset_id: UUID
    asset_name: str | None = None
    asset_code: str | None = None
    application_type: str
    status: str
    report_template_id: UUID | None = None
    created_at: datetime
    updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


# QC action (legacy — kept for backwards compat)

class QcReportActionRequest(BaseModel):
    action: str
    report_details: dict[str, Any]


# ST-116 — typed report-draft update request
# Replaces the free-form dict with validated fields.

class FindingPhotoInfo(BaseModel):
    """Metadata for a photo attached to a specific panel finding."""
    panel_index: int
    storage_url: str
    caption: str | None = None


class PanelRecommendationUpdate(BaseModel):
    """Engineer-edited recommendation text for one panel in this report only."""
    panel_index: int = Field(..., ge=0)
    recommendation_text: str = Field(..., min_length=5, max_length=10000)

    @field_validator("recommendation_text")
    @classmethod
    def validate_panel_recommendation_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped or re.fullmatch(r"[\d\s.,]+", stripped):
            raise ValueError("Panel recommendation must be meaningful descriptive text.")
        if len(stripped) < 5:
            raise ValueError("Panel recommendation must contain at least 5 characters.")
        return stripped


class ReportSignatureInput(BaseModel):
    """Signature captured when the engineer submits or the reviewer approves."""

    method: Literal["typed", "drawn", "uploaded"]
    text: str | None = None
    image_data: str | None = None


class ReportDraftUpdateRequest(BaseModel):
    """
    PUT /api/inspections/{id}/report-draft

    Typed payload for the engineer observation update.
    narrative_html may contain basic HTML from the rich-text editor
    (only b, i, ul, li, p, br tags are allowed — all others stripped server-side).
    recommendation is validated against AI-CDM-09: must not be purely numeric.
    """
    action: str = "draft"          # "draft" | "submit"
    narrative_html: str | None = None
    recommendation: str | None = None
    additional_notes: str | None = None
    finding_photos: list[FindingPhotoInfo] = []
    # Optional per-panel report-only overrides. The approved Recommendation Library snapshot is never changed.
    panel_recommendations: list[PanelRecommendationUpdate] | None = None
    signature: ReportSignatureInput | None = None

    # ── AI-CDM-09 validator: recommendation must not be purely numeric ────────
    from pydantic import field_validator

    @field_validator("recommendation")
    @classmethod
    def validate_recommendation(cls, v: str | None) -> str | None:
        if v is None:
            return v
        stripped = v.strip()
        if not stripped:
            return stripped
        # AI-CDM-09: a recommendation that is purely digits (optionally with
        # dots, commas, spaces) is not a valid textual recommendation.
        import re
        if re.fullmatch(r"[\d\s.,]+", stripped):
            raise ValueError(
                "Recommendation must be descriptive text, not a number. "
                "(AI-CDM-09)"
            )
        if len(stripped) < 5:
            raise ValueError(
                "Recommendation is too short — please provide a meaningful description. "
                "(AI-CDM-09)"
            )
        return stripped


# Analyze proxy

class AnalyzeRequest(BaseModel):
    """
    Body sent by the frontend to trigger AI analysis.

    image_type: "flir" or "optical"
    params: algorithm-specific extra fields forwarded to the AI service.
    """
    image_type: str
    params: dict[str, Any] = {}


class AnalyzeResponse(BaseModel):
    """
    Wrapper returned to the frontend after analysis.
    """
    inspection_id: UUID
    result: dict[str, Any]
    @field_serializer("result")
    def serialize_result(self, value):
        return public_thermal_view(value)


# Admin review

class AdminSectionCommentInput(BaseModel):
    """One inline comment attached to a report section during admin review."""

    section: str = Field(..., min_length=1, max_length=80)
    comment: str = Field(..., min_length=1, max_length=3000)

    @field_validator("section")
    @classmethod
    def validate_section(cls, value: str) -> str:
        normalized = value.strip().lower()
        allowed = {"executive_summary", "methodology", "findings", "recommendations"}
        if normalized not in allowed:
            raise ValueError(f"section must be one of: {', '.join(sorted(allowed))}")
        return normalized

    @field_validator("comment")
    @classmethod
    def validate_comment(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("comment cannot be empty")
        return value


class AdminReviewRequest(BaseModel):
    """
    Body for POST /api/workbench/inspections/{id}/review.

    action: "approve" or "reject"
    rejection_type: required when action is "reject". There is no default.
        "draft"     → inspection becomes Draft. Engineer updates Findings and QC only.
                      The ticket returns to Report Drafted.
        "recapture" → engineer uploads a new image and runs analysis again.
                      The ticket returns to Ready for Inspection.
    remarks: required when action is "reject", optional on approve.
    section_comments: optional inline comments for report sections (REPT-05).
    """
    action: str
    rejection_type: str | None = None   # "draft" | "recapture"
    remarks: str | None = None
    section_comments: list[AdminSectionCommentInput] = Field(default_factory=list)
    signature: ReportSignatureInput | None = None


# Apply report template

class ApplyReportTemplateRequest(BaseModel):
    report_template_id: UUID


# ── Admin / Customer report list schemas ─────────────────────────────────────

class AdminReportListItem(BaseModel):
    id: UUID
    inspection_number: str
    ticket_id: UUID
    ticket_number: str | None = None
    asset_id: UUID
    asset_name: str | None = None
    asset_code: str | None = None
    application_type: str
    status: str
    engineer_name: str | None = None
    submitted_at: datetime | None = None   # when moved to PENDING_ADMIN_REVIEW
    reviewed_at: datetime | None = None    # when approved / rejected

    model_config = ConfigDict(from_attributes=True)


class AdminReportListResponse(BaseModel):
    reports: list[AdminReportListItem]
    total: int


class CustomerReportListItem(BaseModel):
    id: UUID
    inspection_number: str
    ticket_id: UUID
    ticket_number: str | None = None
    asset_id: UUID
    asset_name: str | None = None
    asset_code: str | None = None
    application_type: str
    status: str
    approved_at: datetime | None = None
    # REPT-07
    ticket_title: str | None = None
    ticket_status: str | None = None
    customer_user_id: UUID | None = None
    report_shared_at: datetime | None = None
    acknowledged_by_name: str | None = None
    acknowledged_at: datetime | None = None     # UTC, timezone-aware
    can_acknowledge: bool = False

    model_config = ConfigDict(from_attributes=True)


class CustomerReportListResponse(BaseModel):
    reports: list[CustomerReportListItem]
    total: int

# ── Report version history (ST-118) ──────────────────────────────────────────

class InspectionReportVersionResponse(BaseModel):
    id: UUID
    inspection_id: UUID
    version_number: int
    report_details: dict[str, Any]
    version_status: str
    created_by: UUID | None = None
    created_at: datetime
    submitted_at: datetime | None = None
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    review_remarks: str | None = None

    model_config = ConfigDict(from_attributes=True)
    @field_serializer("report_details")
    def serialize_report_details(self, value):
        return public_thermal_view(value)


class ReportVersionChange(BaseModel):
    field: str
    old_value: Any = None
    new_value: Any = None


class ReportVersionCompareResponse(BaseModel):
    inspection_id: UUID
    from_version: int
    to_version: int
    changes: list[ReportVersionChange]
    total_changes: int

# ── Preliminary critical-finding alert ──────────────────────────────

def _clean_alert_text(value: str, label: str) -> str:
    value = (value or "").strip()
    if len(value) < 5:
        raise ValueError(f"{label} is too short - please provide a meaningful description.")
    if re.fullmatch(r"[\d\s.,]+", value):
        raise ValueError(f"{label} must be descriptive text, not a number.")
    return value


class PreliminaryAlertCreateRequest(BaseModel):
    """
    POST /api/inspections/{id}/preliminary-alerts
    Title, location and measurements are built server-side from the saved
    analysis; the sender only supplies the two text fields (and which finding).
    """
    panel_index: int | None = Field(default=None, ge=0)   # None = overall result
    hazard_description: str = Field(..., max_length=1000)
    immediate_action: str = Field(..., max_length=1000)

    @field_validator("hazard_description")
    @classmethod
    def _check_hazard(cls, v: str) -> str:
        return _clean_alert_text(v, "Risk description")

    @field_validator("immediate_action")
    @classmethod
    def _check_action(cls, v: str) -> str:
        return _clean_alert_text(v, "Immediate action")


class PreliminaryAlertMeasurement(BaseModel):
    label: str
    value: float
    unit: str | None = None


class PreliminaryAlertResponse(BaseModel):
    """Staff view of one alert."""
    alert_id: str
    finding_title: str
    finding_location: str | None = None
    measurements: list[PreliminaryAlertMeasurement] = []
    hazard_description: str
    immediate_action: str
    severity: str = "CRITICAL"
    disclaimer: str
    triggered_by: str | None = None
    triggered_at: str


class PreliminaryAlertSendResponse(BaseModel):
    alert: PreliminaryAlertResponse
    recipients_count: int
    emails_sent: int


class CustomerPreliminaryAlertItem(BaseModel):
    """Customer view: no internal user ids."""
    alert_id: str
    inspection_id: UUID
    inspection_number: str
    ticket_number: str | None = None
    asset_name: str | None = None
    asset_code: str | None = None
    site_name: str | None = None
    application_type: str | None = None
    finding_title: str
    finding_location: str | None = None
    measurements: list[PreliminaryAlertMeasurement] = []
    hazard_description: str
    immediate_action: str
    disclaimer: str
    sent_by: str | None = None
    sent_at: str


# ── REPT-10 — Released report version schemas ─────────────────────────────────

class ReleasedReportVersionResponse(BaseModel):
    id: UUID
    inspection_id: UUID
    version_number: int
    sha256_checksum: str
    released_at: datetime
    released_by: UUID | None = None
    released_by_name: str | None = None
    superseded_by: UUID | None = None
    supersede_reason: str | None = None
    supersede_reviewer: UUID | None = None
    supersede_reviewer_name: str | None = None
    superseded_at: datetime | None = None
    is_current: bool
    pdf_storage_url: str | None = None

    model_config = ConfigDict(from_attributes=True)


class ReleasedReportVersionListResponse(BaseModel):
    versions: list[ReleasedReportVersionResponse]
    total: int


class SupersedeReportRequest(BaseModel):
    """
    POST /api/inspections/{id}/released-versions/{version_id}/supersede

    Both fields are mandatory per REPT-10:
    "supersede requires reason and reviewer"
    """
    reason: str = Field(..., min_length=10, max_length=2000,
                        description="Human-readable reason for superseding the released report")
    reviewer_user_id: UUID = Field(...,
                        description="User ID of the administrator who approved this supersede action")


# ── ST-113 — Findings review schemas (REPT-10 / ANOM-04) ────────────────────

class FindingReviewItem(BaseModel):
    """One engineer decision on a single AI-detected panel finding."""
    panel_index: int = Field(..., ge=0)
    review_decision: str = Field(
        ...,
        description="confirmed | edited | rejected | abstained",
    )
    override_defect_class: str | None = None
    override_severity: str | None = None
    review_note: str | None = None
    recommendation_id: UUID | None = None
    recommendation_version: int | None = Field(None, ge=1)

    @field_validator("review_decision")
    @classmethod
    def _validate_decision(cls, v: str) -> str:
        allowed = {"confirmed", "edited", "rejected", "abstained"}
        if v not in allowed:
            raise ValueError(f"review_decision must be one of {allowed}")
        return v

    @model_validator(mode="after")
    def _recommendation_id_requires_version(self):
        if self.recommendation_id is not None and self.recommendation_version is None:
            raise ValueError(
                "recommendation_version is required when recommendation_id is supplied"
            )
        if self.recommendation_id is None and self.recommendation_version is not None:
            raise ValueError(
                "recommendation_version cannot be supplied without recommendation_id"
            )
        return self


class FindingsReviewRequest(BaseModel):
    """POST /api/inspections/{id}/findings/review"""
    findings: list[FindingReviewItem]


class JointReviewItem(BaseModel):
    location: str = Field(..., min_length=1, max_length=100)
    decision: Literal["confirmed", "rejected"]
    note: str = Field(default="", max_length=2000)


class JointReviewRequest(BaseModel):
    analyzed_at: str = Field(..., min_length=1, max_length=100)
    findings: list[JointReviewItem] = Field(..., min_length=1)


class JointRecommendationEditRequest(BaseModel):
    analyzed_at: str = Field(..., min_length=1, max_length=100)
    location: str = Field(..., min_length=1, max_length=100)
    recommendation_text: str = Field(..., min_length=5, max_length=4000)


class ElectricalPanelReviewItem(BaseModel):
    component_index: int = Field(..., ge=0)
    decision: Literal["confirmed", "corrected", "rejected"]
    component_type: Literal[
        "Contactor",
        "Control Panel SMPS",
        "Control Transformer",
        "MCB",
        "PLC",
        "Relay Board",
        "Thermal Relay",
        "VFD",
    ]
    note: str = Field(default="", max_length=2000)


class ElectricalPanelReviewRequest(BaseModel):
    analyzed_at: str = Field(..., min_length=1, max_length=100)
    findings: list[ElectricalPanelReviewItem] = Field(..., min_length=1)


class RecommendationOptionForFinding(BaseModel):
    id: UUID
    title: str
    recommendation_text: str
    resolved_text: str
    placeholders: list[str] = Field(default_factory=list)
    missing_placeholders: list[str] = Field(default_factory=list)
    is_ready: bool = False
    is_default: bool = False
    version: int

class ThermalClassificationSummary(BaseModel):
    status: Literal["CLASSIFIED", "NOT_CLASSIFIED"]
    reason: str | None = None
    severity: str | None = None


class FindingResponse(BaseModel):
    """Shape of a single finding returned to the frontend."""
    panel_index: int
    defect_class: str | None = None
    confidence: float | None = None
    severity: str | None = None
    thermal_classification: ThermalClassificationSummary | None = None
    low_confidence: bool = False
    min_temp: float | None = None
    avg_temp: float | None = None
    max_temp: float | None = None
    hotspot_image: str | None = None
    # Effective engineer-confirmed classification used for ST-030 matching.
    effective_failure_mode: str | None = None
    effective_defect_class_id: UUID | None = None
    effective_severity: str | None = None
    recommendation_required: bool = True
    recommendation_options: list[RecommendationOptionForFinding] = Field(default_factory=list)
    selected_recommendation_id: UUID | None = None
    selected_recommendation: dict[str, Any] | None = None
    selected_recommendation_is_current: bool = False
    # Engineer review fields (null until reviewed)
    review_decision: str | None = None
    override_defect_class: str | None = None
    override_severity: str | None = None
    review_note: str | None = None


class FindingsReviewResponse(BaseModel):
    """
    GET  /api/inspections/{id}/findings
    POST /api/inspections/{id}/findings/review  (also returns this)
    """
    inspection_id: UUID
    findings: list[FindingResponse]
    all_reviewed: bool
    can_proceed: bool


# ── REPT-08 — Asset trend report schemas ──────────────────────────────────────

class TrendCycleDataPoint(BaseModel):
    """One approved inspection cycle for an asset."""
    inspection_id: UUID
    inspection_number: str
    cycle_label: str          # e.g. "Nov 26"
    inspected_at: datetime
    defect_class: str | None = None
    avg_efficiency: float | None = None
    max_temp: float | None = None
    avg_temp: float | None = None
    critical_count: int = 0
    major_count: int = 0
    minor_count: int = 0
    panels_total: int = 0


class RecurringHotspot(BaseModel):
    """A panel defect that appeared in 2+ inspection cycles."""
    panel_index: int
    defect_class: str
    occurrence_count: int
    first_seen: str           # cycle_label of first occurrence
    last_seen: str            # cycle_label of most recent occurrence
    latest_severity: str | None = None
    latest_max_temp: float | None = None


class AssetTrendReport(BaseModel):
    """
    GET /api/reports/trend?asset_id=...
    Full degradation + hotspot trend for one asset across all approved cycles.
    """
    asset_id: UUID
    asset_name: str
    asset_code: str | None = None
    application_type: str
    total_cycles: int
    first_inspected_at: datetime | None = None
    last_inspected_at: datetime | None = None
    efficiency_delta: float | None = None   # pp change first→last cycle
    cycles: list[TrendCycleDataPoint]
    recurring_hotspots: list[RecurringHotspot]
