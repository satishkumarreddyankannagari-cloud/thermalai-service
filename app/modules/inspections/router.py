from app.core.dependencies import require_permission
from uuid import UUID

from fastapi import Form, APIRouter, Depends, File, Query, UploadFile, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.orm import Session
from app.modules.inspections.findings_export import (
    MEDIA_TYPES,
    FindingsExportFormat,
    export_filename,
    serialize_findings,
)
from app.modules.inspections.models import Inspection
from app.modules.report_access_logs.service import (
    ReportAccessLogService,
)
from fastapi import HTTPException
from app.core.database import get_db
from app.core.dependencies import get_current_user, require_permission
from app.modules.upload_policies.service import validate_and_scan_upload
from app.modules.inspections.schemas import (
    InspectionResponse,
    InspectionSummaryResponse,
    InspectionImageResponse,
    QcReportActionRequest,
    ReportDraftUpdateRequest,
    AnalyzeRequest,
    AnalyzeResponse,
    AdminReviewRequest,
    ApplyReportTemplateRequest,
    InspectionTicketPageResponse,
    AdminReportListResponse,
    CustomerReportListResponse,
    InspectionReportVersionResponse,
    ReportVersionCompareResponse,
    PreliminaryAlertCreateRequest,
    PreliminaryAlertResponse,
    PreliminaryAlertSendResponse,
    CustomerPreliminaryAlertItem,
    ReleasedReportVersionResponse,
    ReleasedReportVersionListResponse,
    SupersedeReportRequest,
    AssetTrendReport,
    FindingsReviewRequest,
    FindingsReviewResponse,
    JointReviewRequest,
    JointRecommendationEditRequest,
    ElectricalPanelReviewRequest,
    EligibleSeverityProfileResponse,
    SeverityProfileAssignmentRequest,
    SeverityProfileAssignmentSummary,
)
from app.modules.inspections.service import InspectionService
from app.modules.radiometric.service import RadiometricService
from app.modules.inspections.severity_profile_service import (
    InspectionSeverityProfileService,
)
from app.modules.users.models import User




def enforce_record_scope(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Defence-in-depth for every ticket/inspection detail and mutation route."""
    from app.core.access import assert_site_visible
    from app.modules.tickets.models import Ticket
    iid = request.path_params.get("inspection_id")
    tid = request.path_params.get("ticket_id")
    if iid:
        inspection = db.get(Inspection, UUID(str(iid)))
        if inspection is None or inspection.is_deleted:
            raise HTTPException(status_code=404, detail="Inspection not found")
        tid = inspection.ticket_id
    aid = request.path_params.get("asset_id")
    if aid:
        from app.modules.assets.models import Asset
        from app.modules.sites.models import Site
        asset = db.get(Asset, UUID(str(aid)))
        site = db.get(Site, asset.site_id) if asset and not asset.is_deleted else None
        if site is None or site.is_deleted:
            raise HTTPException(status_code=404, detail="Asset not found")
        assert_site_visible(db, current_user, site.client_id, site.id)
    if tid:
        ticket = db.get(Ticket, UUID(str(tid)))
        if ticket is None or ticket.is_deleted:
            raise HTTPException(status_code=404, detail="Ticket not found")
        assert_site_visible(db, current_user, ticket.client_id, ticket.site_id)
    return current_user

router = APIRouter(
    prefix="/api/inspections",
    tags=["Inspections"],
)

workbench_router = APIRouter(
    prefix="/api/workbench",
    tags=["Thermal Workbench"],
)

reports_router = APIRouter(
    prefix="/api/reports",
    tags=["Reports"],
)


@router.get(
    "/manufacturers",
    response_model=list[str],
    summary="List supported solar panel manufacturer keys",
    dependencies=[Depends(require_permission("INSPECTIONS_MANUFACTURERS_LIST_VIEW"))],
)
def get_manufacturers():
    """
    Proxy to solar-core-service GET /api/inspections/manufacturers.
    thermalai-service calls solar internally using SOLAR_AI_BASE_URL from .env
    so the browser never needs to know the solar service URL.
    """
    import httpx
    from app.modules.inspections.ai_service_config import SERVICE_URL_MAP

    solar_base = SERVICE_URL_MAP.get("solar", "")
    try:
        with httpx.Client(timeout=10.0) as client:
            response = client.get(f"{solar_base.rstrip('/')}/api/inspections/manufacturers")
        response.raise_for_status()
        return response.json()
    except Exception as e:
        raise HTTPException(
            status_code=502,
            detail=f"Could not reach solar service at {solar_base}: {e}",
        )


@router.get(
    "/tickets",
    response_model=InspectionTicketPageResponse,
    summary="Get inspection tickets, newest first",
)
def get_inspection_tickets(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    current_user: User = Depends(require_permission("INSPECTIONS_TICKETS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    from app.core.access import has_permission
    if not any(has_permission(db, current_user, p) for p in (
        "TICKETS_VIEW", "TICKETS_VIEW_ALL", "MY_TICKETS_VIEW", "INSPECTIONS_ADMIN_REVIEW"
    )):
        raise HTTPException(status_code=403, detail="Ticket view permission required")
    return InspectionService(db).get_site_visited_tickets(
        current_user,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/ai-presets",
    summary="Return AI-supported application types and their allowed image types",
)
def get_ai_presets(
    current_user: User = Depends(require_permission("INSPECTIONS_AI_PRESETS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).get_ai_presets()


@router.post(
    "/{ticket_id}/start",
    dependencies=[Depends(enforce_record_scope)],
    response_model=list[InspectionSummaryResponse],
    status_code=201,
    summary="Create inspection records for all assets × application types",
)
def start_inspection(
    ticket_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_START_CREATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).start_inspection(ticket_id)


@router.get(
    "/ticket/{ticket_id}",
    dependencies=[Depends(enforce_record_scope)],
    response_model=list[InspectionSummaryResponse],
    summary="List all inspections for a ticket",
)
def list_inspections(
    ticket_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_TICKET_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).get_by_ticket(ticket_id)


@router.get(
    "/admin/reports",
    response_model=AdminReportListResponse,
    summary="List inspection reports for admin review (filterable by status)",
)
def get_admin_reports(
    report_status: str | None = None,
    current_user: User = Depends(require_permission("INSPECTIONS_ADMIN_REPORTS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    """
    report_status query param:
      omit / PENDING_ADMIN_REVIEW → pending review queue
      APPROVED                    → completed / approved reports
      ALL                         → every post-analysis inspection
    """
    from app.core.access import has_permission
    if not any(has_permission(db, current_user, p) for p in (
        "INSPECTIONS_ADMIN_REVIEW", "TICKETS_VIEW_ALL", "REPORTS_VIEW"
    )):
        raise HTTPException(status_code=403, detail="Report review list permission required")
    return InspectionService(db).get_admin_reports(report_status, current_user=current_user)


@router.get(
    "/customer/reports",
    response_model=CustomerReportListResponse,
    summary="List approved reports visible to the logged-in customer",
)
def get_customer_reports(
    current_user: User = Depends(
        require_permission("INSPECTIONS_CUSTOMER_REPORTS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return InspectionService(db).get_customer_reports(current_user)


@router.get(
    "/customer/preliminary-alerts",
    response_model=list[CustomerPreliminaryAlertItem],
    summary="Preliminary critical alerts for the logged-in customer",
)
def get_customer_preliminary_alerts(
    current_user: User = Depends(require_permission("PRELIMINARY_ALERT_VIEW")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).get_customer_preliminary_alerts(current_user)

@router.get(
    "/{inspection_id}/preliminary-alerts",
    dependencies=[Depends(enforce_record_scope)],
    response_model=list[PreliminaryAlertResponse],
    summary="Alerts already sent for an inspection",
)
def get_preliminary_alerts(
    inspection_id: UUID,
    current_user: User = Depends(
        require_permission("PRELIMINARY_ALERT_SEND")
    ),
    db: Session = Depends(get_db),
):
    return InspectionService(db).get_preliminary_alerts(
        inspection_id=inspection_id,
        current_user=current_user,
    )

@router.post(
    "/{inspection_id}/preliminary-alerts",
    dependencies=[Depends(enforce_record_scope)],
    response_model=PreliminaryAlertSendResponse,
    status_code=201,
    summary="Send a preliminary critical-finding alert to the customer",
)
def send_preliminary_alert(
    inspection_id: UUID,
    request: PreliminaryAlertCreateRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_PRELIMINARY_ALERTS_CREATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).trigger_preliminary_alert(
        inspection_id=inspection_id,
        data=request,
        current_user=current_user,
    )

@router.get(
    "/customer/{inspection_id}/findings/export",
    response_class=Response,
    responses={
        200: {"content": {media_type: {} for media_type in MEDIA_TYPES.values()}},
        401: {"description": "Authentication required"},
        403: {"description": "Export permission or customer role required"},
        404: {"description": "Inspection unavailable to this customer"},
    },
    summary="ST-127: Export shared inspection findings",
)
def export_customer_findings(
    inspection_id: UUID,
    request: Request,
    file_format: FindingsExportFormat = Query(..., alias="format"),
    current_user: User = Depends(
        require_permission("INSPECTIONS_CUSTOMER_REPORTS_EXPORT_VIEW")
    ),
    db: Session = Depends(get_db),
):
    inspection, rows = InspectionService(db).get_customer_findings_export(
        inspection_id, current_user,
    )
    content = serialize_findings(rows, file_format)
    filename = export_filename(inspection.inspection_number, file_format)

    user_agent = request.headers.get("user-agent")
    ReportAccessLogService(db).record_access(
        inspection=inspection,
        current_user=current_user,
        action="DOWNLOAD",
        ip_address=request.client.host if request.client else None,
        user_agent=user_agent[:500] if user_agent else None,
    )
    db.commit()

    return Response(
        content=content,
        media_type=MEDIA_TYPES[file_format],
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/customer/{inspection_id}/download",
    dependencies=[Depends(enforce_record_scope)],
    summary="Customer download of an approved inspection report PDF",
    responses={200: {"content": {"application/pdf": {}}}},
)
def customer_download_report(
    inspection_id: UUID,
    request: Request,
    current_user: User = Depends(
        require_permission("INSPECTIONS_CUSTOMER_DOWNLOAD_VIEW")
    ),
    db: Session = Depends(get_db),
):
    """
    Serves the PDF for an APPROVED inspection to a customer.
    Scoped to the customer's client — raises 403 if the inspection
    does not belong to the current user's client.
    """
    service = InspectionService(db)

    # REPT-07: customers only get their own company's shared reports.
    service.assert_report_visible(inspection_id, current_user)

    # Verify the inspection belongs to this customer's client
    from sqlalchemy import select
    from app.modules.tickets.models import Ticket as TicketModel
    from app.modules.users.models import User as UserModel

    insp = service.repository.get_by_id(inspection_id)
    if not insp:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Inspection not found.")

    if insp.status != "APPROVED":
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Only approved reports can be downloaded.")

    user = db.get(UserModel, current_user.id)
    if service._is_customer(current_user):
        from app.core.access import allowed_site_ids
        ticket = db.scalar(
            select(TicketModel).where(
                TicketModel.id == insp.ticket_id,
                TicketModel.is_deleted.is_(False),
            )
        )
        if not ticket or ticket.site_id not in allowed_site_ids(db, current_user, ticket.client_id):
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Report not found.")

    pdf_bytes = service.generate_pdf_report(inspection_id, timezone_name=current_user.timezone)

    
    ReportAccessLogService(db).record_access(
        inspection=insp,
        current_user=current_user,
        action="DOWNLOAD",
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    db.commit()

    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="ThermalAI_Report_{insp.inspection_number}.pdf"'
            ),
            "Content-Length": str(len(pdf_bytes)),
            
            "Cache-Control": "no-store",
        },
    )




@router.get(
    "/{inspection_id}/report-versions",
    dependencies=[Depends(enforce_record_scope)],
    response_model=list[InspectionReportVersionResponse],
    summary="Get immutable report version history for an inspection",
)
def get_report_versions(
    inspection_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_REPORT_VERSIONS_VIEW")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).get_report_versions(inspection_id)


@router.get(
    "/{inspection_id}/report-versions/compare",
    dependencies=[Depends(enforce_record_scope)],
    response_model=ReportVersionCompareResponse,
    summary="Compare two saved report versions",
)
def compare_report_versions(
    inspection_id: UUID,
    from_version: int,
    to_version: int,
    current_user: User = Depends(require_permission("INSPECTIONS_REPORT_VERSIONS_COMPARE_VIEW")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).compare_report_versions(
        inspection_id, from_version, to_version
    )

@router.get(
    "/{inspection_id}/eligible-severity-profiles",
    dependencies=[Depends(enforce_record_scope)],
    response_model=list[EligibleSeverityProfileResponse],
    summary="List available severity profiles for an inspection",
)
def list_eligible_severity_profiles(
    inspection_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_DETAILS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return InspectionSeverityProfileService(db).list_eligible(inspection_id)


@router.put(
    "/{inspection_id}/severity-profile",
    dependencies=[Depends(enforce_record_scope)],
    response_model=SeverityProfileAssignmentSummary,
    summary="Assign a severity profile to an inspection",
)
def assign_inspection_severity_profile(
    inspection_id: UUID,
    payload: SeverityProfileAssignmentRequest,
    current_user: User = Depends(
        require_permission("INSPECTIONS_ANALYZE_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return InspectionSeverityProfileService(db).assign(
        inspection_id=inspection_id,
        profile_id=payload.profile_id,
        actor_id=current_user.id,
    )

@router.get(
    "/{inspection_id}",
    dependencies=[Depends(enforce_record_scope)],
    response_model=InspectionResponse,
    summary="Get inspection detail including images and report",
)
def get_inspection(
    inspection_id: UUID,
    request: Request,
    current_user: User = Depends(require_permission("INSPECTIONS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    # REPT-07: customers only see their own company's shared reports.
    InspectionService(db).assert_report_visible(inspection_id, current_user)

    # First retrieve the inspection successfully.
    result = InspectionService(db).get_by_id(inspection_id)

    inspection = db.get(Inspection, inspection_id)

    # Record VIEW only for approved reports.
    if inspection and inspection.status == "APPROVED":

        ReportAccessLogService(db).record_access(
            inspection=inspection,
            current_user=current_user,
            action="VIEW",
            ip_address=(
                request.client.host if request.client else None
            ),
            user_agent=request.headers.get("user-agent"),
        )

        db.commit()

    return result



@router.get("/{inspection_id}/capture-options", dependencies=[Depends(enforce_record_scope)])
def capture_options(
    inspection_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
) -> dict[str, list[dict[str, str]]]:
    from app.core.access import has_permission
    from .capture_tags import check_assignment, options
    if not any(has_permission(db, current_user, code) for code in
               ("INSPECTIONS_IMAGES_CREATE", "INSPECTIONS_IMAGES_UPDATE")):
        raise HTTPException(403, "Image upload access required.")
    inspection = InspectionService(db).repository.get_by_id(inspection_id)
    check_assignment(db, inspection, current_user)
    return options(db, inspection)


def _capture_endpoint(replace: bool):
    permission = "INSPECTIONS_IMAGES_UPDATE" if replace else "INSPECTIONS_IMAGES_CREATE"

    async def capture_pair(
        inspection_id: UUID,
        request_id: UUID = Form(...),
        owner_id: UUID = Form(...),
        asset_id: UUID = Form(...),
        pin_id: UUID | None = Form(None, description="Optional active map or SLD pin for this asset"),
        component_id: UUID | None = Form(None),
        component_label: str | None = Form(None, max_length=100),
        previous_ids: list[UUID] | None = Form(None),
        asset_confirmed: bool = Form(False),
        warning_acknowledged: bool = Form(False),
        flir_sha256: str = Form(..., pattern="^[a-f0-9]{64}$"),
        optical_sha256: str = Form(..., pattern="^[a-f0-9]{64}$"),
        thermal: UploadFile = File(...),
        visual: UploadFile = File(...),
        ambient_c: float | None = Form(None, ge=-273.15, allow_inf_nan=False),
        load_percent: float | None = Form(None, ge=0, allow_inf_nan=False),
        current_a: float | None = Form(None, ge=0, allow_inf_nan=False),
        current_user: User = Depends(require_permission(permission)),
        db: Session = Depends(get_db),
    ):
        from app.common.file_constants import FileParentType
        from app.common.utils import utc_now
        from app.core.minio_client import delete_file
        from app.modules.files.file_metadata_service import FileMetadataService
        from .capture import save_pair
        from .camera_ingestion import read_pair, verified_upload
        for file in (thermal, visual):
            await validate_and_scan_upload(db, file, "INSPECTION_IMAGE")
        return save_pair(
            InspectionService(db), inspection_id, current_user, read_pair(thermal, visual),
            dict(asset_confirmed=asset_confirmed, warning_acknowledged=warning_acknowledged,
                 ambient_c=ambient_c, load_percent=load_percent, current_a=current_a,
                 owner_id=str(owner_id), asset_id=str(asset_id), pin_id=str(pin_id) if pin_id else None,
                 component_id=str(component_id) if component_id else None,
                 component_label=(component_label or "").strip() or None,
                 request_id=str(request_id), previous_ids=[str(i) for i in previous_ids or []],
                 flir_sha256=flir_sha256, optical_sha256=optical_sha256),
            replace, upload=verified_upload, remove=delete_file,
            record=FileMetadataService.record_upload,
            parent_type=FileParentType.INSPECTIONS, now=utc_now(),
        )

    return capture_pair


for _method in ("POST", "PUT"):
    router.add_api_route(
        "/{inspection_id}/image-pair", _capture_endpoint(_method == "PUT"),
        methods=[_method], dependencies=[Depends(enforce_record_scope)],
        response_model=InspectionResponse, status_code=201 if _method == "POST" else 200,
        summary="Save thermal and visual originals before analysis" if _method == "POST"
        else "Replace all inspection images with a new pair before analysis",
    )


@router.post(
    "/{inspection_id}/images",
    dependencies=[Depends(enforce_record_scope)],
    response_model=InspectionImageResponse,
    status_code=201,
    summary="Upload an image for an inspection (stored in MinIO)",
)
async def upload_image(
    inspection_id: UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(require_permission("INSPECTIONS_IMAGES_CREATE")),
    db: Session = Depends(get_db),
):
    await validate_and_scan_upload(db, file, "INSPECTION_IMAGE")
    return InspectionService(db).upload_image(inspection_id, file, current_user)


@router.put(
    "/{inspection_id}/images",
    dependencies=[Depends(enforce_record_scope)],
    response_model=InspectionImageResponse,
    summary="Replace the existing image for an inspection (stored in MinIO)",
)
async def reupload_image(
    inspection_id: UUID,
    file: UploadFile = File(...),
    current_user: User = Depends(require_permission("INSPECTIONS_IMAGES_UPDATE")),
    db: Session = Depends(get_db),
):
    await validate_and_scan_upload(db, file, "INSPECTION_IMAGE")
    return InspectionService(db).reupload_image(inspection_id, file, current_user)


@router.post(
    "/{inspection_id}/qc",
    dependencies=[Depends(enforce_record_scope)],
    response_model=InspectionResponse,
    summary="Save AI result + engineer observations as draft or submit for admin review",
)
def qc_action(
    inspection_id: UUID,
    request: QcReportActionRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_QC_CREATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).qc_action(
        inspection_id=inspection_id,
        action=request.action,
        report_details=request.report_details,
        current_user=current_user,
    )


@router.get(
    "/{inspection_id}/template-library",
    dependencies=[Depends(enforce_record_scope)],
    summary="Return the recommendation library from the inspection's effective report template",
)
def get_inspection_template_library(
    inspection_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_TEMPLATE_LIBRARY_VIEW")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).get_template_library(inspection_id)


@router.put(
    "/{inspection_id}/report-draft",
    dependencies=[Depends(enforce_record_scope)],
    response_model=InspectionResponse,
    summary="ST-116 — Update report draft: typed narrative, recommendation, photos (AI-CDM-09 validated)",
)
def update_report_draft(
    inspection_id: UUID,
    request: ReportDraftUpdateRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_REPORT_DRAFT_UPDATE")),
    db: Session = Depends(get_db),
):
    """
    Replaces the free-form qc endpoint for engineer edits.
    - narrative_html: rich-text HTML (b/i/ul/li/p/br — sanitised server-side)
    - recommendation: validated against AI-CDM-09 (must not be purely numeric)
    - additional_notes: plain text
    - finding_photos: list of { panel_index, storage_url, caption }
    - action: "draft" (save) | "submit" (send for admin review)
    """
    return InspectionService(db).update_report_draft(
        inspection_id=inspection_id,
        data=request,
        current_user=current_user,
    )


@router.get(
    "/{inspection_id}/findings/photos/content",
    summary="ST-116 — Stream an extra finding photo for on-screen preview",
    response_class=StreamingResponse,
)
def get_finding_photo_content(
    inspection_id: UUID,
    storage_url: str = Query(..., min_length=1),
    current_user: User = Depends(require_permission("INSPECTIONS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    """
    The stored photo URL points at private object storage. The browser cannot
    load that URL directly, so the QC thumbnail fetches the bytes through this
    authenticated route instead.
    """
    return InspectionService(db).stream_finding_photo(
        inspection_id=inspection_id,
        storage_url=storage_url,
    )


# ST-107: use the existing detail permissions for each workflow.
_OPTICAL_RESPONSES = {
    200: {"content": {kind: {"schema": {"type": "string", "format": "binary"}}
                      for kind in ("image/jpeg", "image/png", "image/webp", "image/gif")}},
    404: {"description": "Inspection or matching optical image not found"},
    415: {"description": "Unsupported optical preview format"},
    502: {"description": "Image storage unavailable"},
}


@router.get(
    "/{inspection_id}/images/{thermal_file_id}/optical/content",
    dependencies=[Depends(enforce_record_scope)],
    response_class=StreamingResponse,
    responses=_OPTICAL_RESPONSES,
    summary="ST-107 — Stream the optical companion of a thermal image",
)
def get_paired_optical_content(
    inspection_id: UUID,
    thermal_file_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    from app.modules.inspections.optical_pair import stream_paired_optical

    InspectionService(db).assert_report_visible(inspection_id, current_user)
    return stream_paired_optical(db, inspection_id, thermal_file_id)


@workbench_router.get(
    "/inspections/{inspection_id}/images/{thermal_file_id}/optical/content",
    dependencies=[Depends(enforce_record_scope)],
    response_class=StreamingResponse,
    responses=_OPTICAL_RESPONSES,
    summary="ST-107 — Stream paired optical evidence in Thermal Workbench",
)
def get_workbench_paired_optical_content(
    inspection_id: UUID,
    thermal_file_id: UUID,
    current_user: User = Depends(require_permission("WORKBENCH_INSPECTIONS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    from app.modules.inspections.optical_pair import stream_paired_optical

    InspectionService(db).assert_report_visible(inspection_id, current_user)
    return stream_paired_optical(db, inspection_id, thermal_file_id)


@router.post(
    "/{inspection_id}/findings/{panel_index}/photos",
    dependencies=[Depends(enforce_record_scope)],
    summary="ST-116 — Upload an extra photo for a specific panel finding",
    status_code=201,
)
async def upload_finding_photo(
    inspection_id: UUID,
    panel_index: int,
    file: UploadFile = File(...),
    caption: str | None = None,
    current_user: User = Depends(require_permission("INSPECTIONS_FINDINGS_PHOTOS_CREATE")),
    db: Session = Depends(get_db),
):
    """
    Stores the photo in MinIO under inspections/{id}/findings/{panel_index}/
    and appends the URL into report_details.finding_photos[panel_index].
    Returns { storage_url, panel_index, caption }.
    """
    await validate_and_scan_upload(db, file, "FINDING_PHOTO")
    return InspectionService(db).upload_finding_photo(
        inspection_id=inspection_id,
        panel_index=panel_index,
        file=file,
        caption=caption,
        current_user=current_user,
    )


@router.post(
    "/{inspection_id}/images/{image_id}/radiometric/extract",
    dependencies=[Depends(enforce_record_scope)],
    summary="ST-072 — Read float32 °C temperatures and metadata from a stored FLIR R-JPEG",
    status_code=201,
)
def extract_radiometric(
    inspection_id: UUID,
    image_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_ANALYZE_CREATE")),
    db: Session = Depends(get_db),
):
    return RadiometricService(db).extract_from_stored_image(inspection_id, image_id, current_user)


@router.get(
    "/{inspection_id}/radiometric",
    dependencies=[Depends(enforce_record_scope)],
    summary="ST-072 — Get the stored radiometric matrix and metadata for an inspection",
)
def get_radiometric(
    inspection_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    result = RadiometricService(db).get_radiometric(inspection_id)
    if result is None:
        raise HTTPException(status_code=404, detail="No radiometric data has been extracted for this inspection.")
    return result


@router.delete(
    "/{inspection_id}/findings/photos",
    summary="ST-116 — Remove an extra finding photo",
    status_code=204,
)
def delete_finding_photo(
    inspection_id: UUID,
    storage_url: str = Query(..., min_length=1),
    current_user: User = Depends(require_permission("INSPECTIONS_FINDINGS_PHOTOS_CREATE")),
    db: Session = Depends(get_db),
):
    """Remove one extra panel photo from the report and from storage."""
    InspectionService(db).delete_finding_photo(
        inspection_id=inspection_id,
        storage_url=storage_url,
        current_user=current_user,
    )


@router.post(
    "/{inspection_id}/analyze",
    dependencies=[Depends(enforce_record_scope)],
    response_model=AnalyzeResponse,
    summary="Run AI analysis based on inspection application type",
)
def analyze_inspection(
    inspection_id: UUID,
    request: AnalyzeRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_ANALYZE_CREATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).analyze_inspection(
        inspection_id=inspection_id,
        image_type=request.image_type,
        params=request.params,
        current_user=current_user,
    )


# ── ST-113 / REPT-10 / ANOM-04 — Findings Review ─────────────────────────────

@router.post(
    "/{inspection_id}/joints/review",
    dependencies=[Depends(enforce_record_scope)],
    summary="Save experimental joint finding review",
)
def submit_joint_review(
    inspection_id: UUID,
    request: JointReviewRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_FINDINGS_REVIEW_CREATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).submit_joint_review(inspection_id, request, current_user)


@router.post(
    "/{inspection_id}/joints/recommendation",
    dependencies=[Depends(enforce_record_scope)],
    summary="Edit the report recommendation for a confirmed joint finding",
)
def submit_joint_recommendation_edit(
    inspection_id: UUID,
    request: JointRecommendationEditRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_FINDINGS_REVIEW_CREATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).submit_joint_recommendation_edit(inspection_id, request, current_user)

@router.post(
    "/{inspection_id}/electrical-panel/review",
    dependencies=[Depends(enforce_record_scope)],
    summary="Save electrical component classification review",
)
def submit_electrical_panel_review(
    inspection_id: UUID,
    request: ElectricalPanelReviewRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_FINDINGS_REVIEW_CREATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).submit_electrical_panel_review(
        inspection_id, request, current_user
    )

@router.get(
    "/{inspection_id}/findings",
    response_model=FindingsReviewResponse,
    summary="Get AI findings for engineer review (ST-113)",
)
def get_findings(
    inspection_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_FINDINGS_VIEW")),
    db: Session = Depends(get_db),
):
    """
    Derives the finding list from the inspection's stored AI analysis result.
    Returns each panel finding with any previously saved engineer decisions.
    """
    return InspectionService(db).get_findings(inspection_id)


@router.post(
    "/{inspection_id}/findings/review",
    response_model=FindingsReviewResponse,
    summary="Submit engineer decisions for all AI findings (ST-113)",
)
def submit_findings_review(
    inspection_id: UUID,
    request: FindingsReviewRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_FINDINGS_REVIEW_CREATE")),
    db: Session = Depends(get_db),
):
    """
    Persists the engineer's confirm / edit / reject / abstain decisions
    back into report_details.findings_review.
    Returns updated findings with can_proceed flag.
    Ticket cannot proceed to QC report while any finding is abstained or unreviewed.
    """
    return InspectionService(db).submit_findings_review(
        inspection_id=inspection_id,
        request=request,
        current_user=current_user,
    )


@workbench_router.get(
    "/inspections",
    response_model=list[InspectionSummaryResponse],
    summary="List inspections visible in the Thermal Workbench tab",
)
def list_workbench_inspections(
    current_user: User = Depends(require_permission("WORKBENCH_INSPECTIONS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).get_workbench_list(current_user)


@workbench_router.get(
    "/inspections/{inspection_id}",
    dependencies=[Depends(enforce_record_scope)],
    response_model=InspectionResponse,
    summary="Get full inspection detail for Thermal Workbench",
)
def get_workbench_inspection(
    inspection_id: UUID,
    current_user: User = Depends(require_permission("WORKBENCH_INSPECTIONS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    service = InspectionService(db)
    # REPT-07: customers only see their own company's shared reports.
    service.assert_report_visible(inspection_id, current_user)
    return service.get_workbench_detail(inspection_id)


@workbench_router.put(
    "/inspections/{inspection_id}/report-template",
    dependencies=[Depends(enforce_record_scope)],
    response_model=InspectionResponse,
    summary="Apply a report template to an inspection",
)
def apply_inspection_report_template(
    inspection_id: UUID,
    request: ApplyReportTemplateRequest,
    current_user: User = Depends(require_permission("WORKBENCH_INSPECTIONS_REPORT_TEMPLATE_UPDATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).apply_report_template(
        inspection_id=inspection_id,
        report_template_id=request.report_template_id,
        current_user=current_user,
    )


@workbench_router.post(
    "/inspections/{inspection_id}/review",
    dependencies=[Depends(enforce_record_scope)],
    response_model=InspectionResponse,
    summary="Approve or reject an inspection report",
)
def review_inspection(
    inspection_id: UUID,
    request: AdminReviewRequest,
    current_user: User = Depends(require_permission("WORKBENCH_INSPECTIONS_REVIEW_CREATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).admin_review(
        inspection_id=inspection_id,
        action=request.action,
        remarks=request.remarks,
        current_user=current_user,
        rejection_type=request.rejection_type,
        section_comments=[item.model_dump() for item in request.section_comments],
        signature=request.signature,
    )


@router.post(
    "/{inspection_id}/admin-section-comments/{comment_id}/resolve",
    response_model=InspectionResponse,
    summary="Resolve a saved inline admin comment",
)
def resolve_admin_section_comment(
    inspection_id: UUID,
    comment_id: str,
    current_user: User = Depends(require_permission("INSPECTIONS_REPORT_DRAFT_UPDATE")),
    db: Session = Depends(get_db),
):
    return InspectionService(db).resolve_admin_section_comment(
        inspection_id=inspection_id,
        comment_id=comment_id,
        current_user=current_user,
    )



@workbench_router.get(
    "/inspections/{inspection_id}/preview",
    dependencies=[Depends(enforce_record_scope)],
    summary="Preview inspection report PDF",
    responses={200: {"content": {"application/pdf": {}}}},
)
def preview_inspection_report(
    inspection_id: UUID,
    request: Request,
    current_user: User = Depends(require_permission("WORKBENCH_INSPECTIONS_PREVIEW_VIEW")),
    db: Session = Depends(get_db),
):
    service = InspectionService(db)

    # REPT-07: customers only see their own company's shared reports.
    service.assert_report_visible(inspection_id, current_user)

    # 1. Generate PDF first.
    # If generation fails, no PREVIEW log is created.
    pdf_bytes = service.generate_pdf_report(
        inspection_id,
        allow_preview=True,
        timezone_name=current_user.timezone,
    )

    # 2. Retrieve inspection.
    inspection = db.get(Inspection, inspection_id)

    if not inspection:
        raise HTTPException(
            status_code=404,
            detail="Inspection not found.",
        )

    # 3. Record PREVIEW only for released/approved reports.
    # Draft previews are not counted under ST-125.
    if inspection.status == "APPROVED":
        ReportAccessLogService(db).record_access(
            inspection=inspection,
            current_user=current_user,
            action="PREVIEW",
            ip_address=(
                request.client.host if request.client else None
            ),
            user_agent=request.headers.get("user-agent"),
        )

        db.commit()

    # 4. Return PDF for inline browser viewing.
    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'inline; filename="inspection-preview-{inspection_id}.pdf"'
            ),
            "Content-Length": str(len(pdf_bytes)),
            "Cache-Control": "no-store",
        },
    )


@workbench_router.get(
    "/inspections/{inspection_id}/download",
    dependencies=[Depends(enforce_record_scope)],
    summary="Download approved inspection report as PDF",
    responses={200: {"content": {"application/pdf": {}}}},
)
def download_inspection_report(
    inspection_id: UUID,
    request: Request,
    current_user: User = Depends(require_permission("WORKBENCH_INSPECTIONS_DOWNLOAD_VIEW")),
    db: Session = Depends(get_db),
):
    service = InspectionService(db)

    # REPT-07: customers only see their own company's shared reports.
    service.assert_report_visible(inspection_id, current_user)

    # Generate PDF first.
    # If PDF generation fails, no DOWNLOAD log is created.
    pdf_bytes = service.generate_pdf_report(inspection_id, timezone_name=current_user.timezone)

    inspection = db.get(Inspection, inspection_id)

    if not inspection:
        raise HTTPException(
            status_code=404,
            detail="Inspection not found.",
        )

    # Record successful PDF generation.
    ReportAccessLogService(db).record_access(
        inspection=inspection,
        current_user=current_user,
        action="DOWNLOAD",
        ip_address=(
            request.client.host if request.client else None
        ),
        user_agent=request.headers.get("user-agent"),
    )

    db.commit()

    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="inspection-{inspection_id}.pdf"'
            ),
            "Content-Length": str(len(pdf_bytes)),
            "Cache-Control": "no-store",
        },
    )


# =============================================================================
# REPT-10 — Released version history (immutable + SHA-256 checksum)
# =============================================================================

@router.get(
    "/{inspection_id}/released-versions",
    dependencies=[Depends(enforce_record_scope)],
    response_model=ReleasedReportVersionListResponse,
    summary="REPT-10: List all released versions for an inspection",
)
def get_released_versions(
    inspection_id: UUID,
    current_user: User = Depends(require_permission("INSPECTIONS_RELEASED_VERSIONS_VIEW")),
    db: Session = Depends(get_db),
):
    """
    Returns every released version for this inspection, newest first.
    Each version carries a SHA-256 checksum of the PDF stored at release time.
    """
    versions = InspectionService(db).get_released_versions(inspection_id)
    return ReleasedReportVersionListResponse(versions=versions, total=len(versions))


@router.post(
    "/{inspection_id}/released-versions/{version_id}/supersede",
    dependencies=[Depends(enforce_record_scope)],
    summary="REPT-10: Create a superseding version with mandatory reason + reviewer",
    status_code=201,
)
def supersede_released_version(
    inspection_id: UUID,
    version_id: UUID,
    request: SupersedeReportRequest,
    current_user: User = Depends(require_permission("INSPECTIONS_RELEASED_VERSIONS_SUPERSEDE_CREATE")),
    db: Session = Depends(get_db),
):
    """
    Marks the current released version as superseded and creates a new one.
    `reason` is required. The reviewer defaults to the logged-in admin.
    The original version remains retrievable with its checksum intact.
    """
    return InspectionService(db).supersede_released_version(
        inspection_id=inspection_id,
        version_id=version_id,
        reason=request.reason,
        reviewer_user_id=request.reviewer_user_id,
        current_user=current_user,
    )


@router.get(
    "/{inspection_id}/released-versions/{version_id}/download",
    dependencies=[Depends(enforce_record_scope)],
    summary="REPT-10: Download a specific released version PDF",
    responses={200: {"content": {"application/pdf": {}}}},
)
def download_released_version(
    inspection_id: UUID,
    version_id: UUID,
    request: Request,
    current_user: User = Depends(require_permission("INSPECTIONS_RELEASED_VERSIONS_DOWNLOAD_VIEW")),
    db: Session = Depends(get_db),
):
    """
    Downloads the immutable PDF for a specific released version.
    The filename encodes the version number and first 8 chars of the checksum.
    Also logs the DOWNLOAD action in the report access log.
    """
    service = InspectionService(db)
    pdf_bytes, filename = service.download_released_version_pdf(
        inspection_id=inspection_id,
        version_id=version_id,
        current_user=current_user,
    )

    # Log the download in report access history
    from app.modules.inspections.models import Inspection as InspModel
    insp = db.get(InspModel, inspection_id)
    if insp:
        ReportAccessLogService(db).record_access(
            inspection=insp,
            current_user=current_user,
            action="DOWNLOAD",
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
        db.commit()

    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(pdf_bytes)),
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/customer/{inspection_id}/released-versions",
    dependencies=[Depends(enforce_record_scope)],
    response_model=ReleasedReportVersionListResponse,
    summary="REPT-10: Customer — list released versions for their report",
)
def get_customer_released_versions(
    inspection_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTIONS_CUSTOMER_RELEASED_VERSIONS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    """
    Customer-scoped version of get_released_versions.
    Verifies the inspection belongs to the customer's client before returning.
    """
    service = InspectionService(db)
    service.assert_report_visible(inspection_id, current_user)
    versions = service.get_released_versions(inspection_id)
    return ReleasedReportVersionListResponse(versions=versions, total=len(versions))


@router.get(
    "/customer/{inspection_id}/released-versions/{version_id}/download",
    dependencies=[Depends(enforce_record_scope)],
    summary="REPT-10: Customer — download a specific released version PDF",
    responses={200: {"content": {"application/pdf": {}}}},
)
def customer_download_released_version(
    inspection_id: UUID,
    version_id: UUID,
    request: Request,
    current_user: User = Depends(
        require_permission("INSPECTIONS_CUSTOMER_RELEASED_VERSIONS_DOWNLOAD_VIEW")
    ),
    db: Session = Depends(get_db),
):
    """
    Customer download of a specific released version — original version
    remains retrievable even after a superseding version exists.
    """
    service = InspectionService(db)
    service.assert_report_visible(inspection_id, current_user)

    pdf_bytes, filename = service.download_released_version_pdf(
        inspection_id=inspection_id,
        version_id=version_id,
        current_user=current_user,
    )

    # Log the customer download
    from app.modules.inspections.models import Inspection as InspModel
    insp = db.get(InspModel, inspection_id)
    if insp:
        ReportAccessLogService(db).record_access(
            inspection=insp,
            current_user=current_user,
            action="DOWNLOAD",
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
        db.commit()

    return StreamingResponse(
        iter([pdf_bytes]),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(pdf_bytes)),
            "Cache-Control": "no-store",
        },
    )


# =============================================================================
# REPT-08 — Asset trend report (degradation + recurring hotspot tracking)
# =============================================================================

@reports_router.get(
    "/trend",
    response_model=AssetTrendReport,
    summary="REPT-08: Historical trend report for one asset across all approved inspection cycles",
)
def get_asset_trend_report(
    asset_id: UUID,
    from_date: str | None = None,
    to_date: str | None = None,
    current_user: User = Depends(require_permission("REPORTS_TREND_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    """
    Returns degradation trend (efficiency, temperature) and recurring hotspot
    data for a single asset across all its approved inspection cycles.

    Query params:
      asset_id   — required, UUID of the asset
      from_date  — optional ISO date string (YYYY-MM-DD), filters cycles on/after
      to_date    — optional ISO date string (YYYY-MM-DD), filters cycles on/before
    """
    from datetime import datetime

    parsed_from = None
    parsed_to = None

    if from_date:
        try:
            parsed_from = datetime.fromisoformat(from_date)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid from_date format: '{from_date}'. Use YYYY-MM-DD.",
            )

    if to_date:
        try:
            # Include the full to_date day
            parsed_to = datetime.fromisoformat(to_date).replace(
                hour=23, minute=59, second=59
            )
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid to_date format: '{to_date}'. Use YYYY-MM-DD.",
            )

    return InspectionService(db).get_asset_trend_report(
        asset_id=asset_id,
        from_date=parsed_from,
        to_date=parsed_to,
    )
