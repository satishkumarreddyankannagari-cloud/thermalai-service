import base64
import io
import hashlib
import json
import logging
from copy import deepcopy
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException, UploadFile
from app.modules.inspections.camera_ingestion import verified_upload
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.common.file_constants import FileParentType
from app.common.malware.malware_scanner import scanner
from app.common.utils import generate_uuid, to_timezone, utc_now
from app.core.access import has_permission
from app.core.config import settings
from app.core.exceptions import (
    MalwareDetectedException,
    MalwareScanServiceUnavailableException,
)
from app.core.minio_client import download_file as minio_download
from app.core.minio_client import upload_file as minio_upload
from app.modules.assets.models import Asset
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.clients.models import Client
from app.modules.email_notifications.repository import EmailNotificationRepository
from app.modules.email_notifications.service import EmailService
from app.modules.email_notifications.templates import preliminary_alert_template
from app.modules.files.file_metadata_service import FileMetadataService
from app.modules.inspections.findings_export import FindingExportRow, build_export_rows
from app.modules.inspections.models import (
    Inspection,
    InspectionReportComment,
    InspectionReportVersion,
    ReleasedReportVersion,
)
from app.modules.inspections.report_auto_sections import (
    assemble_report_auto_sections,
    standards_cover_label,
    xml_text,
)
from app.modules.inspections.repository import InspectionRepository
from app.modules.inspections.schemas import (
    AssetInfo,
    CustomerPreliminaryAlertItem,
    InspectionImageResponse,
    InspectionResponse,
    InspectionStandardsApproval,
    InspectionSummaryResponse,
    InspectionTicketPageResponse,
    PreliminaryAlertCreateRequest,
    ReportAutoSections,
    TicketForInspectionResponse,
)
from app.modules.inspections.severity_profile_service import (
    InspectionSeverityProfileService,
)
from app.modules.inspections.thermal_report_data import (
    ProtectedThermalMeasurement,
    merge_report_patch,
    public_thermal_view,
    thermal_classification_summary,
    thermal_severity_label,
)
from app.modules.inspections.thermal_severity_classifier import (
    InvalidAnalysisPayload,
    classify_analysis,
    classify_joint_analysis,
)
from app.modules.recommendation_library.ai_content import (
    RECOMMENDATION_SAFETY_NOTE,
    strip_unapproved_ai_content,
)
from app.modules.report_configuration.models import ReportTemplate
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket, TicketAsset
from app.modules.tickets.report_lifecycle_service import REPORT_SHARED_STATUSES
from app.modules.tickets.repository import TicketRepository
from app.modules.upload_policies.service import validate_upload_bytes
from app.modules.users.models import User

# ── Panel manufacturer specs ──────────────────────────────────────────────────
PANEL_INFORMATION: dict[str, dict] = {
    "HT60-156P-260": {
        "AMBIENT_TEMPERATURE": 45,
        "SOLAR_IRRADIANCE": 1,
        "PANEL_LENGTH": 1.64,
        "PANEL_WIDTH": 0.992,
        "POWER_MAXIMUM": 260,
        "VOLTAGE_OPEN_CIRCUIT": 37.6,
        "CURRENT_SHORT_CIRCUIT": 8.97,
        "VOLTAGE_MAXIMUM_POWER": 31.3,
        "CURRENT_MAXIMUM_POWER": 8.32,
        "NOMINAL_OPERATING_CELL_TEMPERATURE": 45,
        "FILL_FACTOR": 0.75,
        "TEMPERATURE_COEFFICIENT": -0.5,
        "TEST_TEMPERATURE": 25,
        "MANUFACTURER_EFFICIENCY": 19.0,
        "YEARLY_DEGRADATION_RATE": 1.5,
    },
    "SOLON Blue 220/16": {
        "AMBIENT_TEMPERATURE": 45,
        "SOLAR_IRRADIANCE": 1,
        "PANEL_LENGTH": 1.64,
        "PANEL_WIDTH": 0.992,
        "POWER_MAXIMUM": 260,
        "VOLTAGE_OPEN_CIRCUIT": 37.7,
        "CURRENT_SHORT_CIRCUIT": 8.95,
        "VOLTAGE_MAXIMUM_POWER": 30.70,
        "CURRENT_MAXIMUM_POWER": 8.52,
        "NOMINAL_OPERATING_CELL_TEMPERATURE": 45,
        "FILL_FACTOR": 0.77,
        "TEMPERATURE_COEFFICIENT": -0.5,
        "TEST_TEMPERATURE": 25,
        "MANUFACTURER_EFFICIENCY": 16.0,
        "YEARLY_DEGRADATION_RATE": 1.5,
    },
}

# Per application type — which image types are supported
# This drives the UI dropdown — no hardcoding in the frontend
APP_TYPE_IMAGE_TYPES: dict[str, list[str]] = {
    "solar":               ["flir", "optical"],
    "solar panel":         ["flir", "optical"],
    "solar panel survey":  ["flir", "optical"],
    "solar_panel":         ["flir", "optical"],
    "solar_panel_survey":  ["flir", "optical"],
    "electrical panel":    ["flir"],
    "electrical_panel":    ["flir"],
    "electric panel":      ["flir"],
    "electric_panel":      ["flir"],
    "transformer":         ["flir"],
    "transformer survey":  ["flir"],
}

logger = logging.getLogger("thermalai")


def _stringify_error_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    try:
        return json.dumps(value)
    except TypeError:
        return str(value).strip()


def _unwrap_error_text(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if not text:
        return ""

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text

    if isinstance(payload, dict):
        for key in ("detail", "message", "error"):
            value = payload.get(key)
            if value is not None:
                nested = _stringify_error_value(value)
                return _unwrap_error_text(nested) if nested and nested != text else nested

    return _stringify_error_value(payload)


def _normalize_ai_service_error(
    upstream_status: int,
    upstream_text: str,
    image_type: str,
) -> tuple[int, str]:
    detail = _unwrap_error_text(upstream_text)
    lowered = detail.lower()
    normalized_type = image_type.strip().lower()

    if normalized_type == "flir" and (
        "invalid flir" in lowered
        or "no metadata encountered" in lowered
        or "thermogram" in lowered
    ):
        return (
            400,
            "The uploaded thermal image is not a valid FLIR radiometric JPG. "
            "Please upload the original FLIR JPG from the camera with embedded "
            "thermal metadata. Downloaded web images, screenshots, WebP files, "
            "and heatmap exports are not supported.",
        )

    if "unknown manufacturer" in lowered:
        return 400, detail or "Select a valid manufacturer before running FLIR analysis."

    if "unsupported file type" in lowered or "use jpg or png" in lowered:
        return 400, detail or "Unsupported image format."

    if "uploaded file is empty" in lowered:
        return 400, "The uploaded image is empty. Please choose a valid file and try again."

    if upstream_status in {400, 401, 403, 404, 415, 422}:
        return upstream_status, detail or "The AI service could not process this request."

    if detail:
        return 502, detail

    return 502, "The AI service could not process this image. Please try again with a supported file."


class InspectionService:
    _SEVERITY_RANK = {
        "broken_cracked": (1, "Critical", "#dc2626"),
        "delamination":   (2, "High", "#ea580c"),
        "dusty":          (3, "Medium", "#ca8a04"),
        "normal":         (4, "Low", "#16a34a"),
    }

    _ALERTABLE_SEVERITIES = {"CRITICAL"}

    def __init__(self, db: Session):
        self.repository = InspectionRepository(db)
        self.db = db

    def _notify_admin_reviewers_report_submitted(
        self,
        inspection: Inspection,
        current_user: User,
    ) -> int:
        """Create in-app notifications for active users who can review reports.

        Admin and Super Admin roles receive notifications automatically (they
        bypass permission checks in app.core.access). Other reviewer roles are
        included only when they have the review and notification-list/count
        permissions required to open and see the notification bell.
        The caller owns the transaction; this method never commits.
        """
        from sqlalchemy import func, or_, select

        from app.modules.notifications.service import NotificationService
        from app.modules.permissions.models import Permission
        from app.modules.role_permissions.models import RolePermission
        from app.modules.roles.models import Role

        required_permissions = (
            "WORKBENCH_INSPECTIONS_REVIEW_CREATE",
            "NOTIFICATIONS_LIST_VIEW",
            "NOTIFICATIONS_UNREAD_COUNT_LIST_VIEW",
        )
        reviewer_role_ids = (
            select(RolePermission.role_id)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .where(
                Permission.name.in_(required_permissions),
                Permission.is_deleted.is_(False),
            )
            .group_by(RolePermission.role_id)
            .having(func.count(func.distinct(Permission.name)) == len(required_permissions))
        )
        normalized_role_name = func.upper(
            func.replace(func.trim(Role.name), " ", "_")
        )
        recipients = self.db.scalars(
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(
                User.is_active.is_(True),
                User.is_deleted.is_(False),
                Role.is_deleted.is_(False),
                or_(
                    normalized_role_name.in_(("ADMIN", "SUPER_ADMIN")),
                    Role.id.in_(reviewer_role_ids),
                ),
            )
            .distinct()
            .order_by(User.id)
        ).all()

        if not recipients:
            logger.warning(
                "No active Admin/reviewer recipients found for inspection submission | inspection_id=%s",
                inspection.id,
            )
            return 0

        ticket = self.db.get(Ticket, inspection.ticket_id)
        actor_name = self._resolve_name(current_user.id) or current_user.email or "A Site Engineer"
        ticket_number = ticket.ticket_number if ticket else None
        now = utc_now()

        for recipient in recipients:
            NotificationService.create_in_transaction(
                db=self.db,
                recipient_user_id=recipient.id,
                actor_user_id=current_user.id,
                ticket_id=inspection.ticket_id,
                notification_type="INSPECTION_REPORT_SUBMITTED",
                title="Inspection report awaiting review",
                message=(
                    f"{actor_name} submitted inspection {inspection.inspection_number}"
                    " for Admin review."
                ),
                metadata_json={
                    "inspection_id": str(inspection.id),
                    "inspection_number": inspection.inspection_number,
                    "ticket_id": str(inspection.ticket_id),
                    "ticket_number": ticket_number,
                    "status": "PENDING_ADMIN_REVIEW",
                    "navigation_target": f"/thermal-workbench?inspectionId={inspection.id}",
                },
                created_at=now,
            )

        logger.info(
            "Created Admin review notifications | inspection_id=%s | recipients=%s",
            inspection.id,
            len(recipients),
        )
        return len(recipients)

    def _notify_engineer_of_review_decision(
        self,
        *,
        inspection: Inspection,
        submitted_version: InspectionReportVersion,
        ticket: Ticket | None,
        current_user: User,
        action: str,
        remarks: str | None,
        rejection_type: str | None,
    ) -> bool:
        """Notify the engineer who submitted the reviewed version.

        The immutable version creator is preferred; the ticket assignee is a
        fallback for older submissions whose version has no creator recorded.
        The caller owns the transaction; this method never commits.
        """
        from app.modules.notifications.service import NotificationService

        recipient_id = submitted_version.created_by or (
            ticket.assigned_site_engineer_id if ticket else None
        )
        if not recipient_id:
            logger.warning(
                "No submitting engineer found for review decision notification | inspection_id=%s",
                inspection.id,
            )
            return False

        recipient = self.db.get(User, recipient_id)
        if not recipient or not recipient.is_active or recipient.is_deleted:
            logger.warning(
                "Submitting engineer is inactive/unavailable for review notification | inspection_id=%s | recipient_id=%s",
                inspection.id,
                recipient_id,
            )
            return False

        reviewer_name = self._resolve_name(current_user.id) or current_user.email or "An Admin"
        ticket_number = ticket.ticket_number if ticket else None
        if action == "approve":
            notification_type = "INSPECTION_REPORT_APPROVED"
            title = "Inspection report approved"
            message = f"Inspection {inspection.inspection_number} was approved by {reviewer_name}."
        else:
            notification_type = "INSPECTION_REPORT_REJECTED"
            title = "Inspection report returned for changes"
            reason = (remarks or "No rejection remarks provided.").strip()
            next_step = (
                " New site images are required."
                if rejection_type == "recapture"
                else " Please revise the report and resubmit it."
            )
            message = (
                f"Inspection {inspection.inspection_number} was returned by {reviewer_name}. "
                f"Reason: {reason}.{next_step}"
            )

        NotificationService.create_in_transaction(
            db=self.db,
            recipient_user_id=recipient.id,
            actor_user_id=current_user.id,
            ticket_id=inspection.ticket_id,
            notification_type=notification_type,
            title=title,
            message=message,
            metadata_json={
                "inspection_id": str(inspection.id),
                "inspection_number": inspection.inspection_number,
                "ticket_id": str(inspection.ticket_id),
                "ticket_number": ticket_number,
                "status": inspection.status,
                "action": action,
                "rejection_type": rejection_type,
                "navigation_target": f"/field-workspace?ticketId={inspection.ticket_id}",
            },
        )
        logger.info(
            "Created inspection review decision notification | inspection_id=%s | recipient_id=%s | action=%s",
            inspection.id,
            recipient.id,
            action,
        )
        return True

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _resolve_name(self, user_id: UUID | None) -> str | None:
        if not user_id:
            return None
        u = self.db.get(User, user_id)
        if not u:
            return None
        return f"{u.first_name or ''} {u.last_name or ''}".strip() or u.email

    def _scan_signature_bytes(self, raw: bytes, file_name: str) -> None:
        try:
            scanner.scan_bytes(raw, file_name=file_name)
        except MalwareDetectedException:
            raise HTTPException(status_code=422, detail="The signature image failed the malware scan.")
        except ValueError:
            raise HTTPException(status_code=422, detail="The signature image is too large. Use a smaller picture.")
        except MalwareScanServiceUnavailableException:
            if (settings.MALWARE_SCAN_FAILURE_POLICY or "closed").lower().strip() == "open":
                logger.warning("Malware scanner unavailable; signature stored unscanned. file=%s", file_name)
                return
            raise HTTPException(status_code=503, detail="Malware scanning is unavailable. Try again later.")

    def _normalize_signature(self, signature, signer_name: str, inspection_id: UUID) -> dict:
        """Keep a typed name, a drawn mark, or an uploaded picture."""
        if signature is None:
            raise HTTPException(
                status_code=422,
                detail="A signature is required before this report can continue.",
            )
        method = (getattr(signature, "method", None) or "").strip().lower()
        signed_at = utc_now().isoformat()
        if method == "typed":
            text = (getattr(signature, "text", None) or "").strip()
            if len(text) < 2:
                raise HTTPException(status_code=422, detail="Type your name to sign.")
            if len(text) > 80:
                raise HTTPException(
                    status_code=422,
                    detail="A typed signature must be 80 characters or less.",
                )
            return {
                "method": "typed",
                "text": text,
                "signed_at": signed_at,
                "signed_by": signer_name,
            }
        if method not in {"drawn", "uploaded"}:
            raise HTTPException(
                status_code=422,
                detail="Choose type, draw, or upload for the signature.",
            )
        image = (getattr(signature, "image_data", None) or "").strip()
        if not image.startswith("data:image/") or "," not in image:
            raise HTTPException(
                status_code=422,
                detail="Draw or upload a signature image.",
            )
        header = image.split(",", 1)[0].lower()
        if "png" not in header and "jpeg" not in header and "jpg" not in header:
            raise HTTPException(
                status_code=422,
                detail="The signature must be a PNG or JPEG image.",
            )
        try:
            raw = base64.b64decode(image.split(",", 1)[1], validate=True)
        except ValueError:
            raise HTTPException(status_code=422, detail="Draw or upload a signature image.")
        ext = "png" if "png" in header else "jpg"
        validate_upload_bytes(
            self.db,
            file_name=f"signature.{ext}",
            content_type="image/png" if ext == "png" else "image/jpeg",
            content=raw,
            category_key="SIGNATURE_IMAGE",
        )
        self._scan_signature_bytes(raw, f"signature.{ext}")
        storage_path = f"inspections/{inspection_id}/signatures/{generate_uuid()}.{ext}"
        minio_upload(
            file_object=io.BytesIO(raw),
            object_name=storage_path,
            content_type="image/png" if ext == "png" else "image/jpeg",
            file_size=len(raw),
        )
        return {
            "method": method,
            "image_key": storage_path,
            "signed_at": signed_at,
            "signed_by": signer_name,
        }

    def _resolve_client_name(self, client_id: UUID | None) -> str | None:
        if not client_id:
            return None
        c = self.db.get(Client, client_id)
        return c.name if c else None

    def _resolve_site_name(self, site_id: UUID | None) -> str | None:
        if not site_id:
            return None
        s = self.db.get(Site, site_id)
        return s.name if s else None

    def _report_time(self, inspection: Inspection, value: datetime | None, timezone_name: str | None = None) -> datetime:
        ticket = self.db.get(Ticket, inspection.ticket_id) if inspection.ticket_id else None
        site = self.db.get(Site, ticket.site_id) if ticket and ticket.site_id else None
        zone = timezone_name or (site.timezone if site and site.timezone else None) or "UTC"
        return to_timezone(value or utc_now(), zone)

    def _asset_name_code(self, asset_id: UUID) -> tuple[str | None, str | None]:
        a = self.db.get(Asset, asset_id)
        return (a.name if a else None, a.code if a else None)

    def _to_image_response(self, f) -> InspectionImageResponse:
        return InspectionImageResponse(
            capture_context=getattr(f, "capture_context", None),
            id=f.id,
            file_name=f.file_name,
            mime_type=f.mime_type,
            file_size=f.file_size,
            storage_url=f.storage_url,
            uploaded_by=f.uploaded_by,
            created_at=f.created_at,
        )

    @staticmethod
    def _ready_library_choice(options: list[dict]) -> dict | None:
        """Use the ready default, or the only ready entry when none is marked default."""
        ready = [option for option in options if option.get("is_ready")]
        default = next((option for option in ready if option.get("is_default")), None)
        if default is not None:
            return default
        if len(ready) == 1:
            return ready[0]
        return None

    def _with_optional_normal_guidance(
        self,
        inspection: Inspection,
        report_details: dict,
    ) -> dict:
        """Show the approved Normal + Advisory library text when the review did not store one.

        Normal guidance is optional, and a single ready library entry is used even
        when it is not flagged as the default. The stored review is left unchanged.
        """
        reviews = report_details.get("findings_review") or []
        if not isinstance(reviews, list) or not reviews:
            return report_details

        from app.modules.recommendation_library.service import RecommendationLibraryService
        from app.modules.severity_configuration.models import DefectClass

        panels = {
            int(panel.get("panel_index", 0)): panel
            for panel in (report_details.get("panels") or [])
            if isinstance(panel, dict)
        }
        asset_name, _asset_code = self._asset_name_code(inspection.asset_id)
        customer_id = self._inspection_customer_id(inspection)
        recommendation_service = RecommendationLibraryService(self.db)
        normal_defect = self.db.scalar(
            select(DefectClass).where(
                func.lower(DefectClass.ai_key) == "normal",
                DefectClass.is_active.is_(True),
            )
        )
        if normal_defect is None:
            return report_details

        filled_reviews = []
        changed = False
        for review in reviews:
            if not isinstance(review, dict):
                filled_reviews.append(review)
                continue
            review = dict(review)
            selection = review.get("recommendation_selection") or {}
            panel = panels.get(int(review.get("panel_index") or 0), {})
            failure_key = str(
                review.get("override_defect_class") or panel.get("defect_class") or ""
            ).strip().lower()
            if (
                review.get("review_decision") not in {"confirmed", "edited"}
                or failure_key != "normal"
                or (isinstance(selection, dict) and selection.get("resolved_text"))
            ):
                filled_reviews.append(review)
                continue

            severity = str(review.get("override_severity") or "Advisory").strip() or "Advisory"
            values = {
                "asset_name": asset_name or "",
                "failure_mode": "Normal",
                "severity": severity,
                "min_temp": panel.get("min_temp"),
                "avg_temp": panel.get("avg_temp"),
                "max_temp": panel.get("max_temp"),
                "delta_t": panel.get("delta_t", panel.get("delta_T")),
                "delta_t_validated": panel.get("delta_t_validated") is True,
            }
            options = recommendation_service.resolve_options_for_finding(
                application_type=inspection.application_type,
                defect_class_id=normal_defect.id,
                severity=severity,
                customer_id=customer_id,
                values=values,
            )
            choice = self._ready_library_choice(options)
            if choice is None:
                filled_reviews.append(review)
                continue
            try:
                review["recommendation_selection"] = (
                    recommendation_service.validate_and_snapshot_selection(
                        recommendation_id=choice["id"],
                        expected_version=choice["version"],
                        application_type=inspection.application_type,
                        defect_class_id=normal_defect.id,
                        severity=severity,
                        customer_id=customer_id,
                        values=values,
                    )
                )
                changed = True
            except HTTPException:
                pass
            filled_reviews.append(review)

        if not changed:
            return report_details
        return {**report_details, "findings_review": filled_reviews}

    def _to_response(
        self,
        inspection: Inspection,
        include_images: bool = False,
        lock_images: bool = False,
    ) -> InspectionResponse:
        name, code = self._asset_name_code(inspection.asset_id)
        ticket = self.db.get(Ticket, inspection.ticket_id)
        images = []
        if include_images:
            images = [
                self._to_image_response(f)
                for f in self.repository.get_images_for_inspection(inspection.id, for_update=lock_images)
            ]
        report_details = inspection.report_details
        # Findings review is stored beside the AI payload. Fold those
        # decisions into the classification every reader sees, including
        # reports that were reviewed before this was persisted.
        if isinstance(report_details, dict) and report_details.get("findings_review"):
            report_details = self._apply_reviewed_classification(report_details)
            report_details = self._with_optional_normal_guidance(inspection, report_details)
        auto_sections = None
        try:
            auto_sections = ReportAutoSections.model_validate(
                assemble_report_auto_sections(
                    self.db,
                    inspection,
                    report_details if isinstance(report_details, dict) else None,
                )
            )
        except Exception:
            auto_sections = None
        saved_approval = inspection.standards_approval
        return InspectionResponse(
            id=inspection.id,
            inspection_number=inspection.inspection_number,
            ticket_id=inspection.ticket_id,
            ticket_number=ticket.ticket_number if ticket else None,
            ticket_title=ticket.title if ticket else None,
            asset_id=inspection.asset_id,
            asset_name=name,
            asset_code=code,
            application_type=inspection.application_type,
            status=inspection.status,
            severity_profile_assignment_locked=(
                InspectionSeverityProfileService(self.db)
                .is_assignment_locked(inspection)
            ),
            report_details=report_details,
            report_template_id=inspection.report_template_id,
            auto_sections=auto_sections,
            images=images,
            created_at=inspection.created_at,
            updated_at=inspection.updated_at,
            severity_profile_id=inspection.severity_profile_id,
            severity_profile_name=inspection.severity_profile_name,
            standards_approval=(
                InspectionStandardsApproval.model_validate(saved_approval)
                if saved_approval is not None
                else None
            ),
            severity_profile_assigned_at=(
                inspection.severity_profile_assigned_at
            ),
            severity_profile_assigned_by=(
                inspection.severity_profile_assigned_by
            ),
        )

    def _to_summary(self, inspection: Inspection) -> InspectionSummaryResponse:
        name, code = self._asset_name_code(inspection.asset_id)
        return InspectionSummaryResponse(
            id=inspection.id,
            inspection_number=inspection.inspection_number,
            ticket_id=inspection.ticket_id,
            asset_id=inspection.asset_id,
            asset_name=name,
            asset_code=code,
            application_type=inspection.application_type,
            status=inspection.status,
            report_template_id=inspection.report_template_id,
            created_at=inspection.created_at,
            updated_at=inspection.updated_at,
            severity_profile_id=inspection.severity_profile_id,
            severity_profile_name=inspection.severity_profile_name,
            severity_profile_assigned_at=(
                inspection.severity_profile_assigned_at
            ),
            severity_profile_assigned_by=(
                inspection.severity_profile_assigned_by
            ),
        )

    # ── Inspection tickets list (SITE_VISITED only) ─────────────────────────

    def get_site_visited_tickets(
        self,
        current_user: User,
        page: int = 1,
        page_size: int = 10,
    ) -> InspectionTicketPageResponse:
        from app.core.access import (
            allowed_client_ids,
            allowed_site_ids,
            can_view_all,
            is_data_unrestricted,
        )
        tickets = self.repository.get_inspection_tickets()
        changed = False
        for ticket in tickets:
            key = (ticket.status or "").strip().upper().replace(" ", "_").replace("-", "_")
            if key in {"REPORT_DRAFTED", "REPORT_REJECTED"}:
                ticket.status = "SITE_VISITED"
                ticket.updated_at = utc_now()
                changed = True
        if changed:
            self.db.commit()
        if not is_data_unrestricted(self.db, current_user):
            permitted_sites = set()
            for cid in allowed_client_ids(self.db, current_user):
                permitted_sites.update(allowed_site_ids(self.db, current_user, cid))
            tickets = [ticket for ticket in tickets if ticket.site_id in permitted_sites]
        # A site engineer can see the site, but Ready for Inspection is their own work.
        if not can_view_all(self.db, current_user, "tickets"):
            tickets = [
                ticket for ticket in tickets
                if ticket.assigned_site_engineer_id == current_user.id
            ]
        total = len(tickets)
        page = max(page, 1)
        page_size = min(max(page_size, 1), 100)
        start = (page - 1) * page_size
        page_tickets = tickets[start:start + page_size]
        total_pages = (total + page_size - 1) // page_size if total else 0

        items = []
        for ticket in page_tickets:
            assets = self.repository.get_assets_for_ticket(ticket.id)
            items.append(
                self._ticket_row(
                    ticket,
                    assets,
                    self._resolve_name(ticket.assigned_site_engineer_id),
                    self._resolve_client_name(ticket.client_id),
                    self._resolve_site_name(ticket.site_id),
                )
            )

        return InspectionTicketPageResponse(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
            normal_count=total,
            draft_count=0,
        )

    def _ticket_row(
        self,
        ticket,
        assets,
        engineer_name: str | None,
        client_name: str | None,
        site_name: str | None,
        inspection=None,
    ) -> TicketForInspectionResponse:
        application_types = (
            [inspection.application_type]
            if inspection is not None
            else ticket.application_types
        )
        return TicketForInspectionResponse(
            id=ticket.id,
            ticket_number=ticket.ticket_number,
            title=ticket.title,
            priority=ticket.priority,
            status=ticket.status,
            client_id=ticket.client_id,
            client_name=client_name,
            site_id=ticket.site_id,
            site_name=site_name,
            due_date=ticket.due_date,
            application_types=application_types,
            assigned_site_engineer_id=ticket.assigned_site_engineer_id,
            assigned_site_engineer_name=engineer_name,
            assets=[
                AssetInfo(id=asset.id, name=asset.name, code=asset.code)
                for asset in assets
                if asset is not None
            ],
            inspection_id=inspection.id if inspection is not None else None,
            inspection_number=(
                inspection.inspection_number if inspection is not None else None
            ),
            inspection_status=inspection.status if inspection is not None else None,
            created_at=ticket.created_at,
            updated_at=ticket.updated_at,
        )

    # ── AI presets (DB-driven) ────────────────────────────────────────────────
    @staticmethod
    def _parse_allowed_image_types(raw: str | None) -> list[str]:
        if not raw:
            return []

        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            # Backward compatibility with comma-separated values
            parsed = raw.split(",")

        if isinstance(parsed, str):
            parsed = [parsed]

        if not isinstance(parsed, list):
            return []

        allowed = {"flir", "optical"}
        result = []

        for item in parsed:
            if not isinstance(item, str):
                continue

            image_type = item.strip().lower()

            if image_type in allowed and image_type not in result:
                result.append(image_type)

        return result

    def get_ai_presets(self) -> dict[str, list[str]]:
        """
        Reads common_config_options where dropdown_key='application_type'
        and ai_service_key is not null.

        Falls back to hardcoded dict if:
        - The ai_service_key column doesn't exist yet (migration not run)
        - The table has no AI-configured rows yet
        """
        try:
            from sqlalchemy import select
            from sqlalchemy.exc import OperationalError, ProgrammingError
            from app.modules.configuration.models import DropdownOption

            rows = list(
                self.db.scalars(
                    select(DropdownOption).where(
                        DropdownOption.dropdown_key == "application_type",
                        DropdownOption.is_active.is_(True),
                        DropdownOption.ai_service_key.isnot(None),
                    ).order_by(DropdownOption.sort_order.asc())
                ).all()
            )

            if rows:
                return {
                    row.value: self._parse_allowed_image_types(
                        row.allowed_image_types
                    )
                    for row in rows
                }
        except (OperationalError, ProgrammingError) as exc:
            message = str(getattr(exc, "orig", exc)).lower()
            missing_column = (
                "ai_service_key" in message
                and ("no such column" in message or "unknown column" in message)
            )
            if not missing_column:
                raise

        # Fallback: hardcoded dict until migration is run + admin configures DB
        return APP_TYPE_IMAGE_TYPES

    # ── Start inspection ──────────────────────────────────────────────────────

    def start_inspection(self, ticket_id: UUID) -> list[InspectionSummaryResponse]:
        ticket = self.db.get(Ticket, ticket_id)
        if not ticket or ticket.is_deleted:
            raise HTTPException(status_code=404, detail="Ticket not found.")

        from sqlalchemy import select
        asset_ids = list(
            self.db.scalars(
                select(TicketAsset.asset_id).where(
                    TicketAsset.ticket_id == ticket_id,
                    TicketAsset.is_deleted.is_(False),
                )
            ).all()
        )
        application_types = [
            t.strip() for t in (ticket.application_types or []) if t and t.strip()
        ]

        now = utc_now()
        for asset_id in asset_ids:
            for app_type in application_types:
                existing = self.repository.get_by_ticket_asset_application(
                    ticket_id=ticket_id,
                    asset_id=asset_id,
                    application_type=app_type,
                )
                if existing:
                    continue
                inspection = Inspection(
                    id=generate_uuid(),
                    inspection_number=f"INS-{generate_uuid().hex[:10].upper()}",
                    ticket_id=ticket_id,
                    asset_id=asset_id,
                    application_type=app_type,
                    status="PENDING",
                    report_details=None,
                    created_at=now,
                    updated_at=None,
                    is_deleted=False,
                    deleted_at=None,
                )
                self.repository.create(inspection)

        self.db.commit()
        inspections = self.repository.get_by_ticket_id(ticket_id)
        return [self._to_summary(i) for i in inspections]

    # ── Get inspections by ticket ─────────────────────────────────────────────

    def get_by_ticket(self, ticket_id: UUID) -> list[InspectionSummaryResponse]:
        return [
            self._to_summary(i)
            for i in self.repository.get_by_ticket_id(ticket_id)
        ]

    # ── Get single inspection ─────────────────────────────────────────────────

    def get_by_id(self, inspection_id: UUID) -> InspectionResponse:
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        try:
            self._ensure_finding_photos_recorded(inspection)
        except Exception:
            self.db.rollback()
            inspection = self.repository.get_by_id(inspection_id) or inspection
        return self._to_response(inspection, include_images=True)

    # ── Upload image ──────────────────────────────────────────────────────────

    def upload_image(
        self,
        inspection_id: UUID,
        file: UploadFile,
        current_user: User,
    ) -> InspectionImageResponse:
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        # REPT-07 (Option B): no new images until the re-visit is rescheduled.
        self._assert_no_pending_revisit(inspection)
        self._assert_image_change_allowed(inspection)

        file_bytes = file.file.read()
        file_size = len(file_bytes)
        if file_size == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        validate_upload_bytes(
            self.db,
            file_name=file.filename or "",
            content_type=file.content_type,
            content=file_bytes,
            category_key="INSPECTION_IMAGE",
        )

        file_id = generate_uuid()
        ext = (file.filename or "image").rsplit(".", 1)[-1].lower()
        storage_path = f"inspections/{inspection_id}/{file_id}.{ext}"

        verified_upload(
            file_object=io.BytesIO(file_bytes),
            object_name=storage_path,
            content_type=file.content_type,
            file_size=file_size,
        )

        record = FileMetadataService.record_upload(
            db=self.db,
            parent_type=FileParentType.INSPECTIONS,
            parent_id=inspection_id,
            purpose="inspection_image",
            scan_sha256=hashlib.sha256(file_bytes).hexdigest(),
            file_name=file.filename or f"{file_id}.{ext}",
            mime_type=file.content_type,
            file_size=file_size,
            storage_path=storage_path,
            uploaded_by=current_user.id,
            file_id=file_id,
        )

        # Auto-advance status to IMAGE_UPLOADED
        if inspection.status in ("PENDING", "IN_PROGRESS"):
            inspection.status = "IMAGE_UPLOADED"
            inspection.updated_at = utc_now()
            self.repository.update(inspection)
            self._sync_ticket_from_inspections(inspection.ticket_id)

        self.db.commit()

        from app.modules.radiometric.service import RadiometricService
        RadiometricService(self.db).extract_best_effort(inspection_id, file.filename or "", file_bytes, current_user)
        return self._to_image_response(record)

    # ── Re-upload image (replace existing) ───────────────────────────────────

    def reupload_image(
        self,
        inspection_id: UUID,
        file: UploadFile,
        current_user: User,
    ) -> InspectionImageResponse:
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        # REPT-07 (Option B): no new images until the re-visit is rescheduled.
        self._assert_no_pending_revisit(inspection)
        self._assert_image_change_allowed(inspection)

        file_bytes = file.file.read()
        file_size = len(file_bytes)
        if file_size == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        validate_upload_bytes(
            self.db,
            file_name=file.filename or "",
            content_type=file.content_type,
            content=file_bytes,
            category_key="INSPECTION_IMAGE",
        )

        # Soft-delete all existing images for this inspection
        existing_images = self.repository.get_images_for_inspection(inspection_id)
        now = utc_now()
        for img in existing_images:
            img.is_deleted = True
            img.deleted_at = now

        file_id = generate_uuid()
        ext = (file.filename or "image").rsplit(".", 1)[-1].lower()
        storage_path = f"inspections/{inspection_id}/{file_id}.{ext}"

        verified_upload(
            file_object=io.BytesIO(file_bytes),
            object_name=storage_path,
            content_type=file.content_type,
            file_size=file_size,
        )

        record = FileMetadataService.record_upload(
            db=self.db,
            parent_type=FileParentType.INSPECTIONS,
            parent_id=inspection_id,
            purpose="inspection_image",
            scan_sha256=hashlib.sha256(file_bytes).hexdigest(),
            file_name=file.filename or f"{file_id}.{ext}",
            mime_type=file.content_type,
            file_size=file_size,
            storage_path=storage_path,
            uploaded_by=current_user.id,
            file_id=file_id,
        )

        # Reset status so engineer can run fresh analysis
        inspection.status = "IMAGE_UPLOADED"
        inspection.report_details = None
        inspection.updated_at = now
        self.repository.update(inspection)
        self._sync_ticket_from_inspections(inspection.ticket_id)

        self.db.commit()

        from app.modules.radiometric.service import RadiometricService
        RadiometricService(self.db).extract_best_effort(inspection_id, file.filename or "", file_bytes, current_user)
        return self._to_image_response(record)

    # ── ST-116: typed report-draft update (narrative, recommendation, photos) ──

    # Allowed HTML tags for the rich-text narrative (server-side sanitisation)
    _ALLOWED_TAGS = {"b", "i", "strong", "em", "ul", "ol", "li", "p", "br", "span"}

    @staticmethod
    def _strip_html(html: str) -> str:
        """
        Very lightweight HTML sanitiser — keeps _ALLOWED_TAGS, strips the rest.
        Uses stdlib html.parser so no extra dependency.
        """
        from html.parser import HTMLParser

        class _Sanitiser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.out: list[str] = []

            def handle_starttag(self, tag, attrs):
                if tag in InspectionService._ALLOWED_TAGS:
                    self.out.append(f"<{tag}>")

            def handle_endtag(self, tag):
                if tag in InspectionService._ALLOWED_TAGS:
                    self.out.append(f"</{tag}>")

            def handle_data(self, data):
                import html as _html
                self.out.append(_html.escape(data))

        s = _Sanitiser()
        s.feed(html or "")
        return "".join(s.out)

    def update_report_draft(
        self,
        inspection_id: UUID,
        data,          # ReportDraftUpdateRequest
        current_user: "User",
    ) -> "InspectionResponse":
        """
        ST-116 — typed update for engineer narrative, recommendation,
        additional notes and per-finding photo metadata.

        action = "draft"  → status DRAFT          (save and keep editing)
        action = "submit" → status PENDING_ADMIN_REVIEW (send for review)
        """
        from app.modules.inspections.schemas import ReportDraftUpdateRequest
        action = (data.action or "draft").strip().lower()
        if action not in ("draft", "submit"):
            raise HTTPException(
                status_code=400,
                detail="action must be 'draft' or 'submit'.",
            )

        inspection = self.repository.get_by_id(inspection_id, for_update=True)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        if inspection.status == "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="Report is already approved and cannot be modified.",
            )

        if inspection.status == "PENDING_ADMIN_REVIEW":
            raise HTTPException(
                status_code=409,
                detail="This report is already submitted for admin review.",
            )

        previous_status = inspection.status

        # Keep the AI payload, then fold the engineer's findings decisions
        # into the classification the QC step and admin review display.
        existing = self._apply_reviewed_classification(inspection.report_details or {})

        # Sanitise narrative HTML (strip disallowed tags)
        narrative_html = self._strip_html(data.narrative_html or "")

        # Convert finding_photos list → keyed by panel_index for easy merging
        photos_by_panel: dict[str, list[dict]] = {}
        for fp in (data.finding_photos or []):
            key = str(fp.panel_index)
            photos_by_panel.setdefault(key, []).append({
                "storage_url": fp.storage_url,
                "caption":     fp.caption or "",
            })

        # Apply optional engineer edits to the panel-wise recommendation snapshot.
        # These edits are scoped to this inspection report and never mutate the
        # approved Recommendation Library entry/version.
        updated_findings_review = None
        if data.panel_recommendations is not None:
            updated_findings_review = [
                dict(row)
                for row in (existing.get("findings_review") or [])
                if isinstance(row, dict)
            ]
            reviews_by_panel = {
                int(row["panel_index"]): row
                for row in updated_findings_review
                if row.get("panel_index") is not None
            }
            seen_panel_indexes: set[int] = set()
            for panel_edit in data.panel_recommendations:
                panel_index = int(panel_edit.panel_index)
                if panel_index in seen_panel_indexes:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Duplicate panel recommendation edit for Panel {panel_index + 1}.",
                    )
                seen_panel_indexes.add(panel_index)

                review = reviews_by_panel.get(panel_index)
                if review is None:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Panel {panel_index + 1} has no saved Findings Review record.",
                    )
                selection = review.get("recommendation_selection") or {}
                if (
                    review.get("review_decision") not in {"confirmed", "edited"}
                    or not selection.get("recommendation_id")
                    or not selection.get("resolved_text")
                ):
                    raise HTTPException(
                        status_code=422,
                        detail=f"Panel {panel_index + 1} does not have a selected approved recommendation to edit.",
                    )

                edited_text = str(panel_edit.recommendation_text).strip()
                approved_text = str(selection.get("resolved_text") or "").strip()
                if edited_text == approved_text:
                    # Returning the text to its approved value clears the report-only override.
                    review.pop("engineer_recommendation_text", None)
                    review.pop("engineer_recommendation_edited_at", None)
                    review.pop("engineer_recommendation_edited_by", None)
                else:
                    review["engineer_recommendation_text"] = edited_text
                    review["engineer_recommendation_edited_at"] = utc_now().isoformat()
                    review["engineer_recommendation_edited_by"] = str(current_user.id)

        # Merge engineer fields into report_details.
        engineer_patch: dict = {
            "narrative_html":     narrative_html,
            "narrative_observations": narrative_html,   # keep legacy key in sync
            "recommendation":     data.recommendation or "",
            "additional_notes":   data.additional_notes or "",
            "finding_photos":     photos_by_panel,
            "engineer_updated_at": utc_now().isoformat(),
        }
        if action == "submit":
            signer = self._resolve_name(current_user.id) or ""
            engineer_patch["engineer_name"] = signer
            engineer_patch["engineer_signature"] = self._normalize_signature(
                data.signature, signer, inspection.id
            )
        if updated_findings_review is not None:
            engineer_patch["findings_review"] = updated_findings_review
        merged = {**existing, **engineer_patch}

        if action == "submit":
            self._assert_recommendations_ready_for_submission(inspection, merged)

        if action == "draft":
            new_status    = "DRAFT"
            ticket_status = self._TICKET_STATUS_REPORT_DRAFTED
        else:
            new_status    = "PENDING_ADMIN_REVIEW"

        from sqlalchemy.orm.attributes import flag_modified
        inspection.report_details = merged
        flag_modified(inspection, "report_details")
        inspection.status         = new_status
        inspection.updated_at     = utc_now()
        self.repository.update(inspection)
        self._sync_ticket_from_inspections(inspection.ticket_id)
        self._create_report_version(
            inspection, merged, "DRAFT" if action == "draft" else "SUBMITTED", current_user
        )
        if action == "submit" and previous_status != "PENDING_ADMIN_REVIEW":
            self._notify_admin_reviewers_report_submitted(inspection, current_user)
        self.db.commit()
        return self._to_response(inspection, include_images=True)

    # ── ST-116: per-finding photo upload ─────────────────────────────────────

    def upload_finding_photo(
        self,
        inspection_id: UUID,
        panel_index: int,
        file: "UploadFile",
        caption: str | None,
        current_user: "User",
    ) -> dict:
        """
        Upload an extra photo for a specific panel finding.
        Stored in MinIO under inspections/{id}/findings/{panel}/
        Returns { storage_url, panel_index, caption }.
        """
        import io as _io

        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        if inspection.status == "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="Report is approved — findings cannot be modified.",
            )

        file_bytes = file.file.read()
        file_size  = len(file_bytes)
        if file_size == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")

        ct = (file.content_type or "").lower()
        validate_upload_bytes(
            self.db,
            file_name=file.filename or "",
            content_type=ct,
            content=file_bytes,
            category_key="FINDING_PHOTO",
        )

        ext         = (file.filename or "photo").rsplit(".", 1)[-1].lower()
        file_id     = generate_uuid()
        object_name = f"inspections/{inspection_id}/findings/{panel_index}/{file_id}.{ext}"

        minio_upload(
            file_object=_io.BytesIO(file_bytes),
            object_name=object_name,
            content_type=ct,
            file_size=file_size,
        )

        from app.modules.files.file_metadata_service import FileMetadataService
        from app.common.file_constants import FileParentType

        FileMetadataService.record_upload(
            db=self.db,
            parent_type=FileParentType.INSPECTIONS,
            parent_id=inspection_id,
            purpose=f"finding_photo_panel_{panel_index}",
            file_name=file.filename or f"{file_id}.{ext}",
            mime_type=ct,
            file_size=file_size,
            storage_path=object_name,
            uploaded_by=current_user.id,
            file_id=file_id,
        )

        storage_url = FileMetadataService.build_storage_url(object_name)

        # Copy before mutating. SQLAlchemy does not notice an in-place JSON edit,
        # so the previous save left the file in storage but not on the report.
        from sqlalchemy.orm.attributes import flag_modified
        rd = dict(inspection.report_details or {})
        finding_photos = dict(rd.get("finding_photos") or {})
        key = str(panel_index)
        items = list(finding_photos.get(key) or [])
        items.append({
            "storage_url": storage_url,
            "caption":     caption or "",
        })
        finding_photos[key] = items
        rd["finding_photos"] = finding_photos
        inspection.report_details = rd
        flag_modified(inspection, "report_details")
        inspection.updated_at     = utc_now()
        self.repository.update(inspection)
        self.db.commit()

        return {
            "storage_url": storage_url,
            "panel_index": panel_index,
            "caption":     caption or "",
        }

    @staticmethod
    def _object_name_from_storage_url(storage_url: str) -> str | None:
        """Return the object key inside a storage URL built for this bucket."""
        from urllib.parse import unquote
        from app.core.minio_client import MINIO_BUCKET

        raw = (storage_url or "").strip()
        marker = f"/{MINIO_BUCKET}/"
        idx = raw.find(marker)
        if idx < 0:
            return None
        object_name = unquote(raw[idx + len(marker):].split("?", 1)[0]).lstrip("/")
        if not object_name or ".." in object_name.split("/"):
            return None
        return object_name

    def _ensure_finding_photos_recorded(self, inspection: "Inspection") -> None:
        """
        Attach finding-photo files to report_details when the upload saved the
        file but the JSON column did not change.
        """
        from sqlalchemy import select
        from sqlalchemy.orm.attributes import flag_modified
        from app.modules.files.models import FileMaster

        files = list(self.db.scalars(
            select(FileMaster).where(
                FileMaster.parent_type == "inspections",
                FileMaster.parent_id == inspection.id,
                FileMaster.is_deleted.is_(False),
                FileMaster.purpose.like("finding_photo_panel_%"),
            ).order_by(FileMaster.created_at.asc())
        ).all())
        if not files:
            return

        rd = dict(inspection.report_details or {})
        raw_photos = rd.get("finding_photos")
        photos = dict(raw_photos) if isinstance(raw_photos, dict) else {}
        changed = False
        for record in files:
            suffix = (record.purpose or "").rsplit("_", 1)[-1]
            if not suffix.isdigit():
                continue
            items = list(photos.get(suffix) or [])
            if any(
                isinstance(item, dict) and item.get("storage_url") == record.storage_url
                for item in items
            ):
                photos[suffix] = items
                continue
            items.append({"storage_url": record.storage_url, "caption": ""})
            photos[suffix] = items
            changed = True

        if not changed:
            return

        rd["finding_photos"] = photos
        inspection.report_details = rd
        flag_modified(inspection, "report_details")
        self.repository.update(inspection)
        self.db.commit()

    def stream_finding_photo(self, inspection_id: UUID, storage_url: str):
        """
        Stream a finding photo that belongs to this inspection.
        The file row is the source of truth; the report JSON can lag behind it.
        """
        from sqlalchemy import select
        from fastapi.responses import StreamingResponse
        from app.core.minio_client import get_file
        from app.modules.files.models import FileMaster

        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        record = self.db.scalar(
            select(FileMaster).where(
                FileMaster.parent_type == "inspections",
                FileMaster.parent_id == inspection_id,
                FileMaster.is_deleted.is_(False),
                FileMaster.storage_url == storage_url,
                FileMaster.purpose.like("finding_photo_panel_%"),
            )
        )
        object_name = record.storage_path if record else None
        expected_prefix = f"inspections/{inspection_id}/findings/"
        if not object_name or not object_name.startswith(expected_prefix):
            raise HTTPException(status_code=404, detail="Finding photo not found.")

        ext = object_name.rsplit(".", 1)[-1].lower()
        media = {
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "png": "image/png",
            "webp": "image/webp",
            "gif": "image/gif",
            "tif": "image/tiff",
            "tiff": "image/tiff",
        }.get(ext, "application/octet-stream")

        try:
            file_obj = get_file(object_name)
        except Exception:
            raise HTTPException(status_code=404, detail="Finding photo could not be loaded.")

        def iterfile():
            try:
                while True:
                    chunk = file_obj.read(64 * 1024)
                    if not chunk:
                        break
                    yield chunk
            finally:
                file_obj.close()
                file_obj.release_conn()

        filename = object_name.rsplit("/", 1)[-1]
        return StreamingResponse(
            iterfile(),
            media_type=media,
            headers={
                "Content-Disposition": f'inline; filename="{filename}"',
                "Cache-Control": "private, max-age=3600",
            },
        )

    def delete_finding_photo(
        self,
        inspection_id: UUID,
        storage_url: str,
        current_user: "User",
    ) -> None:
        """Remove one extra finding photo from the report and mark its file deleted."""
        from sqlalchemy import select
        from sqlalchemy.orm.attributes import flag_modified
        from app.core.minio_client import delete_file
        from app.modules.files.models import FileMaster

        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        if inspection.status == "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="Report is approved — findings cannot be modified.",
            )

        record = self.db.scalar(
            select(FileMaster).where(
                FileMaster.parent_type == "inspections",
                FileMaster.parent_id == inspection_id,
                FileMaster.is_deleted.is_(False),
                FileMaster.storage_url == storage_url,
                FileMaster.purpose.like("finding_photo_panel_%"),
            )
        )

        rd = dict(inspection.report_details or {})
        raw_photos = rd.get("finding_photos")
        photos = dict(raw_photos) if isinstance(raw_photos, dict) else {}
        removed_from_report = False
        for panel, items in list(photos.items()):
            if not isinstance(items, list):
                continue
            kept = [
                item for item in items
                if not (isinstance(item, dict) and item.get("storage_url") == storage_url)
            ]
            if len(kept) != len(items):
                photos[panel] = kept
                removed_from_report = True

        if record is None and not removed_from_report:
            raise HTTPException(status_code=404, detail="Finding photo not found.")

        if record is not None:
            try:
                delete_file(record.storage_path)
            except Exception:
                pass
            now = utc_now()
            record.is_deleted = True
            record.deleted_at = now
            record.updated_at = now

        if removed_from_report or record is not None:
            rd["finding_photos"] = photos
            inspection.report_details = rd
            flag_modified(inspection, "report_details")
            inspection.updated_at = utc_now()
            self.repository.update(inspection)

        self.db.commit()

    # Fields maintained by the workflow, not part of the report content.
    _REPORT_VERSION_METADATA_FIELDS = {
        "engineer_updated_at",
        "auto_drafted_at",
        "approved_by",
        "approved_at",
        "rejected_by",
        "rejected_at",
        "rejection_remarks",
        "rejection_type",
        "remarks",
        "admin_section_comments",
    }

    @classmethod
    def _report_content_for_versioning(cls, value):
        """Remove workflow metadata before comparing report content."""
        if isinstance(value, dict):
            return {
                key: cls._report_content_for_versioning(item)
                for key, item in value.items()
                if key not in cls._REPORT_VERSION_METADATA_FIELDS
            }
        if isinstance(value, list):
            return [cls._report_content_for_versioning(item) for item in value]
        return value

    # ── Config-driven defect class helpers ───────────────────────────────────
    # Replaces every hardcoded _AUTO_REC / _SEVERITY_RANK / _ACTION_MAP dict.
    # Data comes from common_config_options (same table the UI reads from).

    def _load_defect_config(self) -> dict:
        """Load active failure-mode labels/severity from existing masters.

        Deliberately does not return a corrective action. A severity dropdown
        description is not an approved recommendation; ST-030 recommendations
        are resolved only from recommendation_library_entries.
        """
        from app.modules.severity_configuration.models import DefectClass
        from app.modules.configuration.models import DropdownOption

        defect_rows = list(
            self.db.scalars(
                select(DefectClass)
                .where(DefectClass.is_active.is_(True))
                .order_by(DefectClass.sort_order.asc())
            ).all()
        )
        severity_rows = list(
            self.db.scalars(
                select(DropdownOption)
                .where(
                    DropdownOption.dropdown_key == "severity",
                    DropdownOption.is_active.is_(True),
                )
                .order_by(DropdownOption.sort_order.asc())
            ).all()
        )
        severity_rank = {
            row.value.strip().lower(): row.sort_order
            for row in severity_rows
        }
        return {
            row.ai_key.strip().lower(): {
                "id": row.id,
                "label": row.display_label.strip(),
                "severity": (row.default_severity or "").strip(),
                "rank": severity_rank.get((row.default_severity or "").strip().lower(), 999),
            }
            for row in defect_rows
        }

    def _create_report_version(
        self, inspection: Inspection, report_details: dict,
        version_status: str, current_user: User | None,
    ) -> InspectionReportVersion:
        from sqlalchemy import select

        latest = self.db.scalar(
            select(InspectionReportVersion)
            .where(InspectionReportVersion.inspection_id == inspection.id)
            .order_by(InspectionReportVersion.version_number.desc())
            .limit(1)
        )
        # Version snapshots contain report content only. Review metadata lives
        # on the version row (reviewed_by/reviewed_at/review_remarks), not in
        # report_details where it would pollute content comparisons.
        snapshot = deepcopy({
            key: value
            for key, value in (report_details or {}).items()
            if key not in self._REPORT_VERSION_METADATA_FIELDS
        })
        comparable_snapshot = self._report_content_for_versioning(snapshot)
        now = utc_now()

        # A save that only changes timestamps/review metadata is not a new
        # report version. Submitting the same draft promotes that draft to
        # SUBMITTED rather than creating another version.
        if latest and latest.version_status in {"DRAFT", "SUBMITTED"}:
            latest_content = self._report_content_for_versioning(
                latest.report_details or {}
            )
            if latest_content == comparable_snapshot:
                if version_status == "SUBMITTED" and latest.version_status == "DRAFT":
                    latest.version_status = "SUBMITTED"
                    latest.submitted_at = now
                    self.db.flush()
                return latest

        # A rejected snapshot is immutable. Any subsequent save starts a new
        # revision, even if the engineer resubmits unchanged content.
        next_number = (latest.version_number if latest else 0) + 1
        version = InspectionReportVersion(
            inspection_id=inspection.id,
            version_number=next_number,
            report_details=snapshot,
            version_status=version_status,
            created_by=current_user.id if current_user else None,
            created_at=now,
            submitted_at=now if version_status == "SUBMITTED" else None,
        )
        self.db.add(version)
        self.db.flush()
        return version

    def get_report_versions(self, inspection_id: UUID) -> list[InspectionReportVersion]:
        from sqlalchemy import select
        if not self.repository.get_by_id(inspection_id):
            raise HTTPException(status_code=404, detail="Inspection not found.")
        stmt = select(InspectionReportVersion).where(
            InspectionReportVersion.inspection_id == inspection_id
        ).order_by(InspectionReportVersion.version_number.desc())
        return list(self.db.scalars(stmt).all())

    @staticmethod
    def _flatten_report(data: dict | None, prefix: str = "") -> dict:
        flattened = {}
        for key, value in (data or {}).items():
            if key in InspectionService._REPORT_VERSION_METADATA_FIELDS:
                continue
            name = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, dict):
                flattened.update(InspectionService._flatten_report(value, name))
            else:
                flattened[name] = value
        return flattened

    def compare_report_versions(
        self, inspection_id: UUID, from_version: int, to_version: int
    ) -> dict:
        from sqlalchemy import select
        if from_version == to_version:
            raise HTTPException(status_code=400, detail="Select two different report versions.")
        if not self.repository.get_by_id(inspection_id):
            raise HTTPException(status_code=404, detail="Inspection not found.")
        rows = self.db.scalars(select(InspectionReportVersion).where(
            InspectionReportVersion.inspection_id == inspection_id,
            InspectionReportVersion.version_number.in_([from_version, to_version]),
        )).all()
        by_number = {row.version_number: row for row in rows}
        old, new = by_number.get(from_version), by_number.get(to_version)
        if not old or not new:
            raise HTTPException(status_code=404, detail="One or both report versions were not found.")
        old_data = self._flatten_report(public_thermal_view(old.report_details))
        new_data = self._flatten_report(public_thermal_view(new.report_details))
        changes = [
            {"field": key, "old_value": old_data.get(key), "new_value": new_data.get(key)}
            for key in sorted(set(old_data) | set(new_data))
            if old_data.get(key) != new_data.get(key)
        ]
        return {
            "inspection_id": inspection_id, "from_version": from_version,
            "to_version": to_version, "changes": changes,
            "total_changes": len(changes),
        }

    # ── QC action (draft / submit for admin review) ───────────────────────────

    def qc_action(
        self,
        inspection_id: UUID,
        action: str,
        report_details: dict,
        current_user: User,
    ) -> InspectionResponse:
        action = action.strip().lower()
        if action not in ("draft", "submit"):
            raise HTTPException(
                status_code=400,
                detail="action must be 'draft' or 'submit'.",
            )

        inspection = self.repository.get_by_id(inspection_id, for_update=True)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        if inspection.status == "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="Report is already approved and cannot be modified.",
            )

        previous_status = inspection.status

        # Merge existing AI result with engineer-supplied fields
        existing = inspection.report_details or {}
        try:
            protected_merge = merge_report_patch(
                existing,
                report_details,
            )
        except ProtectedThermalMeasurement as exc:
            raise HTTPException(
                status_code=409,
                detail=str(exc),
            ) from exc

        merged = self._apply_reviewed_classification(protected_merge)

        if action == "submit":
            self._assert_recommendations_ready_for_submission(inspection, merged)

        if action == "draft":
            new_status = "DRAFT"
            ticket_status = self._TICKET_STATUS_REPORT_DRAFTED
        else:
            new_status = "PENDING_ADMIN_REVIEW"

        from sqlalchemy.orm.attributes import flag_modified
        inspection.report_details = merged
        flag_modified(inspection, "report_details")
        inspection.status = new_status
        inspection.updated_at = utc_now()
        self.repository.update(inspection)
        self._sync_ticket_from_inspections(inspection.ticket_id)

        # Preserve an immutable report snapshot.
        self._create_report_version(
            inspection, merged, "DRAFT" if action == "draft" else "SUBMITTED", current_user
        )
        if action == "submit" and previous_status != "PENDING_ADMIN_REVIEW":
            self._notify_admin_reviewers_report_submitted(inspection, current_user)

        self.db.commit()
        return self._to_response(inspection, include_images=True)

    # ── Template recommendation library ──────────────────────────────────────

    def get_template_library(self, inspection_id: UUID) -> dict:
        """
        Returns { recommendation_library: list[str] } from the effective
        report template for this inspection.  Falls back to [] if no template
        is configured so the frontend never gets an error.
        """
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        # ST-030: new inspections must not receive legacy unkeyed template
        # recommendations. Their approved recommendations are retrieved per
        # finding through RecommendationLibraryService.
        if (inspection.report_details or {}).get("recommendation_library_enforced"):
            return {"recommendation_library": []}

        # 1. Use the explicitly assigned template if present
        template = None
        if inspection.report_template_id:
            template = self.db.get(ReportTemplate, inspection.report_template_id)
            if template and (template.is_deleted or not template.is_active):
                template = None  # assigned template is gone — fall through to effective

        # 2. Otherwise resolve via ticket → client → effective template fallback
        if template is None:
            from app.modules.report_configuration.repository import ReportTemplateRepository
            ticket = self.db.get(Ticket, inspection.ticket_id)
            client_id = ticket.client_id if ticket else None
            template = ReportTemplateRepository(self.db).get_effective_template(client_id)

        if template is None or not template.recommendation_library:
            return {"recommendation_library": []}

        # Normalise — old DB rows may have stored dicts instead of plain strings
        library: list[str] = []
        for item in template.recommendation_library:
            if isinstance(item, str):
                library.append(item)
            elif isinstance(item, dict):
                parts = [item.get("title", ""), item.get("content", "")]
                text = ": ".join(p for p in parts if p).strip(": ")
                if text:
                    library.append(text)
        return {"recommendation_library": library}

    def _image_for_analysis(self, images, image_type: str):
        """Use the stored file that matches the analysis type.

        Bulk upload keeps both the FLIR and the optical photo on the same
        inspection. The newest file is often the optical one, so analysis
        must pick the file of the requested type.
        """
        from .capture import select_capture
        wanted = (image_type or "").strip().lower()
        capture = select_capture(images, wanted)
        if capture is not None:
            return capture
        if wanted in ("flir", "optical") and images:
            from app.modules.inspection_bulk_upload.models import (
                InspectionBulkUploadImage,
            )

            typed_ids = set(
                self.db.scalars(
                    select(InspectionBulkUploadImage.file_id).where(
                        InspectionBulkUploadImage.file_id.in_(
                            [image.id for image in images]
                        ),
                        InspectionBulkUploadImage.is_deleted.is_(False),
                        InspectionBulkUploadImage.image_type == wanted,
                    )
                ).all()
            )
            matched = [image for image in images if image.id in typed_ids]
            if not matched and wanted == "flir":
                matched = [
                    image
                    for image in images
                    if "flir" in (image.file_name or "").lower()
                ]
            if matched:
                return max(matched, key=lambda image: image.created_at)
        return max(images, key=lambda image: image.created_at)

    # ── Analyze proxy ─────────────────────────────────────────────────────────
    # Reads inspection.application_type → looks up DropdownOption.ai_service_key
    # → gets service URL from .env via SERVICE_URL_MAP
    # → downloads image from MinIO → calls AI service → saves result to DB

    def _assert_analysis_writable(self, inspection: Inspection) -> None:
        if inspection.status == "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="Approved reports cannot be replaced by analysis.",
            )

        released_id = self.db.scalar(
            select(ReleasedReportVersion.id)
            .where(
                ReleasedReportVersion.inspection_id == inspection.id,
            )
            .limit(1)
        )

        if released_id is not None:
            raise HTTPException(
                status_code=409,
                detail="Released reports cannot be replaced by analysis.",
            )

    def _attach_joint_recommendations(self, payload: dict, application_type: str) -> dict:
        """Attach the approved default recommendation for each classified joint finding."""
        from app.modules.inspections.joint_severity_seed import JOINT_DEFECT_AI_KEY
        from app.modules.recommendation_library.service import RecommendationLibraryService
        from app.modules.severity_configuration.models import DefectClass

        findings = (payload.get("joint_analysis") or {}).get("findings") or []
        if not findings:
            return payload

        defect = self.db.scalar(
            select(DefectClass).where(
                DefectClass.ai_key == JOINT_DEFECT_AI_KEY,
                DefectClass.is_active.is_(True),
            )
        )
        recommendation_service = RecommendationLibraryService(self.db)
        for finding in findings:
            finding["recommendation"] = None
            severity = finding.get("severity")
            if not severity or defect is None:
                continue
            options = recommendation_service.resolve_options_for_finding(
                application_type=application_type,
                defect_class_id=defect.id,
                severity=severity,
                customer_id=None,
                values={
                    "asset_name": "",
                    "failure_mode": defect.display_label,
                    "severity": severity,
                    "min_temp": None,
                    "avg_temp": None,
                    "max_temp": finding.get("maximum_temperature_c"),
                    "delta_t": None,
                    "delta_t_validated": False,
                },
            )
            ready = [option for option in options if option["is_ready"]]
            if not ready:
                continue
            chosen = next((o for o in ready if o["is_default"]), ready[0])
            finding["recommendation"] = {
                "id": str(chosen["id"]),
                "title": chosen["title"],
                "text": chosen["resolved_text"],
                "version": chosen["version"],
                "severity": chosen["severity"],
            }
        return payload

    def analyze_inspection(
        self,
        inspection_id: UUID,
        image_type: str,
        params: dict,
        current_user: User | None = None,
    ) -> dict:
        import httpx
        from sqlalchemy import select, func
        from app.modules.inspections.ai_service_config import (
            ANALYZE_PATH_TEMPLATE,
            SERVICE_URL_MAP,
        )
        from app.modules.configuration.models import DropdownOption
        from app.core.minio_client import download_file as minio_download

        # 1. Load inspection
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        self._assert_image_change_allowed(inspection)

        self._assert_analysis_writable(inspection)

        # 2. Find which AI service handles this application_type
        app_type_lower = inspection.application_type.strip().lower()
        config = self.db.scalar(
            select(DropdownOption).where(
                DropdownOption.dropdown_key == "application_type",
                DropdownOption.is_active.is_(True),
                DropdownOption.ai_service_key.isnot(None),
                func.lower(DropdownOption.value) == app_type_lower,
            )
        )
        if not config or not config.ai_service_key:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"No AI service configured for application type "
                    f"'{inspection.application_type}'. "
                    f"Add it in Configuration → Application Types."
                ),
            )

        service_key = config.ai_service_key
        normalized_app_type = " ".join(app_type_lower.replace("_", " ").split())
        is_thermalnxg_panel = (
            service_key == "electric"
            and normalized_app_type in {"electrical panel", "electric panel"}
        )
        if service_key == "joints":
            import os

            if os.getenv("JOINTS_EXPERIMENTAL_ENABLED", "").lower() != "true":
                raise HTTPException(
                    status_code=403,
                    detail="Experimental joints analysis is disabled.",
                )
        base_url = SERVICE_URL_MAP.get(service_key, "")
        if not base_url:
            raise HTTPException(
                status_code=500,
                detail=(
                    f"AI service URL for '{service_key}' is not set. "
                    f"Add {service_key.upper()}_AI_BASE_URL to .env."
                ),
            )

        # 3. Get the latest uploaded image for this inspection from MinIO
        images = self.repository.get_images_for_inspection(inspection_id)
        if not images:
            raise HTTPException(
                status_code=404,
                detail="No images found for this inspection. Upload an image first.",
            )
        latest_image = self._image_for_analysis(images, image_type)

        try:
            image_bytes = minio_download(latest_image.storage_path)
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to fetch image from storage: {exc}",
            ) from exc

        # 4. Build the URL and call the AI service internally
        # e.g. http://localhost:8002/api/solar/analyze/flir
        if service_key == "joints":
            if image_type.strip().lower() != "flir":
                raise HTTPException(status_code=422, detail="Joints analysis requires a FLIR image.")
            analyze_path = "/api/thermal/analyze/joint-detection"
        elif is_thermalnxg_panel:
            if image_type.strip().lower() != "flir":
                raise HTTPException(status_code=422, detail="Electrical panel analysis requires a FLIR image.")
            analyze_path = "/predict"
        else:
            analyze_path = ANALYZE_PATH_TEMPLATE.format(
                service_key=service_key,
                image_type=image_type.strip().lower(),
            )
        ai_url = f"{base_url.rstrip('/')}{analyze_path}"

        # httpx multipart data= requires all values to be strings.
        # Integers (e.g. panel_age) are silently dropped otherwise,
        # which causes the AI service to complain "file is required"
        # because the malformed multipart request is rejected outright.
        params = dict(params or {})
        if service_key != "joints" and not is_thermalnxg_panel and image_type.strip().lower() == "flir" and not str(params.get("manufacturer") or "").strip():
            asset = self.db.get(Asset, inspection.asset_id)
            from app.modules.configuration.models import SiteManufacturer

            nameplate = self.db.scalar(
                select(SiteManufacturer).where(
                    SiteManufacturer.asset_id == inspection.asset_id,
                    SiteManufacturer.is_active.is_(True),
                )
            )
            asset_manufacturer = nameplate.name if nameplate else None
            if not asset_manufacturer and asset:
                asset_manufacturer = asset.manufacturer
            if asset_manufacturer:
                params["manufacturer"] = asset_manufacturer

        if service_key != "joints" and not is_thermalnxg_panel and image_type.strip().lower() == "flir" and str(params.get("manufacturer") or "").strip():
            from app.modules.configuration.models import SiteManufacturer

            analysis_asset = self.db.get(Asset, inspection.asset_id)
            scope = [SiteManufacturer.asset_id == inspection.asset_id]
            if analysis_asset and analysis_asset.site_id:
                scope.append(SiteManufacturer.site_id == analysis_asset.site_id)
            spec_record = self.db.scalar(
                select(SiteManufacturer).where(
                    or_(*scope),
                    func.lower(SiteManufacturer.name) == str(params["manufacturer"]).strip().lower(),
                    SiteManufacturer.is_active.is_(True),
                    SiteManufacturer.specifications.isnot(None),
                )
            )
            if spec_record and spec_record.specifications:
                params["specifications"] = json.dumps(spec_record.specifications)

        str_params = {k: str(v) for k, v in params.items() if v is not None}

        severity_profile_snapshot = None
        if not is_thermalnxg_panel:
            severity_profile_snapshot = (
                InspectionSeverityProfileService(self.db)
                .prepare_analysis(inspection_id)
            )

        try:
            with httpx.Client(timeout=300.0) as client:
                response = client.post(
                    ai_url,
                    files={"file": (latest_image.file_name, image_bytes, latest_image.mime_type or "application/octet-stream")},
                    data=str_params,  # all values are strings — safe for multipart
                )
            response.raise_for_status()
            ai_result: dict = response.json()
            if not isinstance(ai_result, dict):
                raise HTTPException(
                    status_code=502,
                    detail="AI service returned an invalid response format.",
                )
            if service_key == "joints":
                from app.modules.inspections.thermal_inspection_analysis import (
                    InvalidJointAnalysis,
                    map_joint_analysis,
                )
                try:
                    ai_result = map_joint_analysis(ai_result)
                except InvalidJointAnalysis as exc:
                    logger.warning("Invalid joints analysis | inspection_id=%s: %s", inspection_id, exc)
                    raise HTTPException(
                        status_code=502, detail="Joints service returned invalid analysis data."
                    ) from exc
            elif is_thermalnxg_panel:
                from app.modules.inspections.electrical_panel_analysis import (
                    InvalidElectricalPanelAnalysis,
                    map_electrical_panel_analysis,
                )
                try:
                    ai_result = map_electrical_panel_analysis(ai_result)
                except InvalidElectricalPanelAnalysis as exc:
                    logger.warning(
                        "Invalid electrical panel analysis | inspection_id=%s: %s",
                        inspection_id,
                        exc,
                    )
                    raise HTTPException(
                        status_code=502,
                        detail="Electrical panel service returned invalid analysis data.",
                    ) from exc
            ai_result = strip_unapproved_ai_content(ai_result)
            if is_thermalnxg_panel:
                # Persist the actual server-selected source, never a client guess.
                ai_result["electrical_panel_analysis"]["source_thermal_file_id"] = str(latest_image.id)
            if not is_thermalnxg_panel:
                try:
                    if service_key == "joints":
                        ai_result = classify_joint_analysis(
                            ai_result,
                            severity_profile_snapshot,
                            image_id=latest_image.id,
                        )
                        ai_result = self._attach_joint_recommendations(
                            ai_result,
                            inspection.application_type,
                        )
                    else:
                        ai_result = classify_analysis(
                            ai_result,
                            severity_profile_snapshot,
                            service_key=service_key,
                            image_type=image_type,
                            image_id=latest_image.id,
                        )
                except InvalidAnalysisPayload as exc:
                    raise HTTPException(
                        status_code=502,
                        detail="AI service returned an invalid analysis payload.",
                    ) from exc
        except httpx.HTTPStatusError as exc:
            normalized_status, normalized_detail = _normalize_ai_service_error(
                exc.response.status_code,
                exc.response.text,
                image_type,
            )
            logger.warning(
                "AI service returned an error | inspection_id=%s image_type=%s "
                "upstream_status=%s ai_url=%s upstream_body=%s normalized_detail=%s",
                inspection_id,
                image_type,
                exc.response.status_code,
                ai_url,
                exc.response.text,
                normalized_detail,
            )
            raise HTTPException(
                status_code=normalized_status,
                detail=normalized_detail,
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Could not reach AI service at {ai_url}: {exc}",
            ) from exc

        # 5. Save AI result + auto-draft (ST-114)
        # After analysis completes we immediately transition to DRAFT so the
        # engineer lands on a pre-filled report instead of a blank QC form.
        # The draft is pre-populated with:
        #   • All AI fields (panels, classification, temperatures, efficiency…)
        #   • A placeholder narrative the engineer refines
        #   • An auto-selected recommendation from priority_map where available
        # Reload current report under a lock before merging and saving.
        inspection = self.repository.get_by_id(
            inspection_id,
            for_update=True,
        )
        if inspection is None:
            raise HTTPException(
                status_code=404,
                detail="Inspection not found.",
            )

        self._assert_analysis_writable(inspection)
        existing = inspection.report_details or {}
        existing = dict(inspection.report_details or {})
        if service_key == "joints":
            existing.pop("joint_review", None)
        if is_thermalnxg_panel:
            existing.pop("electrical_panel_review", None)
        if service_key == "joints" and (
            existing.get("panels") or existing.get("image_classification")
        ):
            raise HTTPException(
                status_code=409,
                detail="Existing non-joints analysis cannot be replaced with joints analysis.",
            )
        if existing.get("rejection_type") == "recapture":
            for key in (
                "rejection_type",
                "rejection_remarks",
                "rejected_by",
                "rejected_at",
                "admin_section_comments",
            ):
                existing.pop(key, None)

        # Build placeholder narrative from AI result
        electrical_analysis = ai_result.get("electrical_panel_analysis") or {}
        electrical_components = electrical_analysis.get("components") or []
        panels_detected = ai_result.get("panels_detected", 0) or 0
        cls_info        = ai_result.get("image_classification") or {}
        defect_top      = cls_info.get("defect_class", "")
        conf_top        = cls_info.get("confidence", 0) * 100

        narrative_lines: list[str] = [
            f"Thermal inspection conducted on asset "
            f"<b>{inspection.application_type}</b>.",
        ]
        if panels_detected:
            narrative_lines.append(
                f"<b>{panels_detected}</b> solar panel(s) detected and analysed."
            )
        if is_thermalnxg_panel:
            narrative_lines.append(
                f"<b>{len(electrical_components)}</b> electrical component(s) detected and classified."
            )
        if defect_top:
            narrative_lines.append(
                f"Overall AI classification: <b>"
                f"{defect_top.replace('_', ' ').title()}</b> "
                f"({conf_top:.0f}% confidence)."
            )
        narrative_lines.append(
            "<i>Please review and refine this narrative before submitting.</i>"
        )
        auto_narrative = "<p>" + "</p><p>".join(narrative_lines) + "</p>"

        # ST-030: do not create a generic/hard-coded recommendation here.
        # The engineer's Findings Review screen will retrieve active approved
        # library options for each finding and persist the selected entry/version.
        draft_patch = {
            "narrative_html": auto_narrative,
            "narrative_observations": auto_narrative,
            "recommendation": "",
            "recommendation_library_enforced": not is_thermalnxg_panel,
            "additional_notes": "",
            "auto_drafted_at": utc_now().isoformat(),
        }

        capture = getattr(latest_image, "capture_context", None)
        if capture:
            draft_patch["capture_context"] = dict(capture)
            if capture.get("ambient_c") is not None:
                draft_patch["ambient_temperature_c"] = capture["ambient_c"]
        inspection.report_details = {**existing, **ai_result, **draft_patch}
        inspection.status         = "DRAFT"
        inspection.updated_at     = utc_now()
        self.repository.update(inspection)
        self._sync_ticket_from_inspections(inspection.ticket_id)
        # AI-generated report is the initial immutable report version.
        self._create_report_version(
            inspection, inspection.report_details, "DRAFT", current_user
        )
        self.db.commit()

        return {"inspection_id": inspection_id, "result": ai_result}

    # ── ST-113 / REPT-10 — Findings Review ───────────────────────────────────

    def submit_joint_review(self, inspection_id: UUID, request, current_user: User):
        inspection = self.repository.get_by_id(inspection_id, for_update=True)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        if inspection.status != "DRAFT":
            raise HTTPException(status_code=409, detail="Joint findings can only be reviewed in a draft.")
        self._assert_analysis_writable(inspection)
        details = dict(inspection.report_details or {})
        analysis = details.get("joint_analysis")
        if not isinstance(analysis, dict) or details.get("analyzed_at") != request.analyzed_at:
            raise HTTPException(status_code=409, detail="Analysis changed. Reload the findings before reviewing.")
        findings = analysis.get("findings")
        if not isinstance(findings, list) or not findings:
            raise HTTPException(status_code=422, detail="There are no joint findings to review.")
        locations = [row.get("location") for row in findings if isinstance(row, dict)]
        submitted = [item.location for item in request.findings]
        if (
            len(locations) != len(findings)
            or len(set(locations)) != len(locations)
            or len(set(submitted)) != len(submitted)
            or set(submitted) != set(locations)
        ):
            raise HTTPException(status_code=422, detail="Review every current finding exactly once.")
        review = {
            "analyzed_at": request.analyzed_at,
            "reviewed_at": utc_now().isoformat(),
            "reviewed_by": str(current_user.id),
            "findings": [
                {"location": item.location, "decision": item.decision, "note": item.note.strip()}
                for item in request.findings
            ],
        }
        # Keep recommendation edits for findings that are still confirmed.
        previous_review = details.get("joint_review")
        if isinstance(previous_review, dict) and previous_review.get("analyzed_at") == request.analyzed_at:
            previous_items = {
                row.get("location"): row
                for row in previous_review.get("findings", [])
                if isinstance(row, dict)
            }
            for item in review["findings"]:
                previous = previous_items.get(item["location"], {})
                if item["decision"] == "confirmed" and previous.get("engineer_recommendation_text"):
                    for key in ("engineer_recommendation_text", "engineer_recommendation_edited_at", "engineer_recommendation_edited_by"):
                        item[key] = previous[key]
        details["joint_review"] = review
        inspection.report_details = details
        inspection.updated_at = utc_now()
        self.repository.update(inspection)
        self._create_report_version(inspection, details, "DRAFT", current_user)
        self.db.commit()
        return review

    def submit_joint_recommendation_edit(self, inspection_id: UUID, request, current_user: User):
        inspection = self.repository.get_by_id(inspection_id, for_update=True)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        if inspection.status != "DRAFT":
            raise HTTPException(status_code=409, detail="Joint recommendations can only be edited in a draft.")
        self._assert_analysis_writable(inspection)
        details = dict(inspection.report_details or {})
        analysis = details.get("joint_analysis")
        if not isinstance(analysis, dict) or details.get("analyzed_at") != request.analyzed_at:
            raise HTTPException(status_code=409, detail="Analysis changed. Reload the findings before editing.")
        review = details.get("joint_review")
        if not isinstance(review, dict) or review.get("analyzed_at") != request.analyzed_at:
            raise HTTPException(status_code=409, detail="Confirm the joint findings before editing recommendations.")
        review_item = next(
            (row for row in review.get("findings", []) if isinstance(row, dict) and row.get("location") == request.location),
            None,
        )
        if review_item is None or review_item.get("decision") != "confirmed":
            raise HTTPException(status_code=422, detail="Only confirmed joint findings have a recommendation to edit.")
        finding = next(
            (row for row in analysis.get("findings", []) if isinstance(row, dict) and row.get("location") == request.location),
            None,
        )
        approved = (finding or {}).get("recommendation") or {}
        approved_text = str(approved.get("text") or "").strip()
        if not approved_text:
            raise HTTPException(status_code=422, detail="This joint has no approved recommendation to edit.")

        edited_text = request.recommendation_text.strip()
        if edited_text == approved_text:
            # Returning the text to its approved value clears the override.
            review_item.pop("engineer_recommendation_text", None)
            review_item.pop("engineer_recommendation_edited_at", None)
            review_item.pop("engineer_recommendation_edited_by", None)
        else:
            review_item["engineer_recommendation_text"] = edited_text
            review_item["engineer_recommendation_edited_at"] = utc_now().isoformat()
            review_item["engineer_recommendation_edited_by"] = str(current_user.id)

        details["joint_review"] = review
        inspection.report_details = details
        inspection.updated_at = utc_now()
        self.repository.update(inspection)
        self._create_report_version(inspection, details, "DRAFT", current_user)
        self.db.commit()
        return review

    def submit_electrical_panel_review(self, inspection_id: UUID, request, current_user: User):
        from app.modules.inspections.electrical_panel_analysis import COMPONENT_TYPES

        inspection = self.repository.get_by_id(inspection_id, for_update=True)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        if inspection.status != "DRAFT":
            raise HTTPException(status_code=409, detail="Electrical findings can only be reviewed in a draft.")
        self._assert_analysis_writable(inspection)
        details = dict(inspection.report_details or {})
        analysis = details.get("electrical_panel_analysis")
        if not isinstance(analysis, dict) or details.get("analyzed_at") != request.analyzed_at:
            raise HTTPException(status_code=409, detail="Analysis changed. Reload the findings before reviewing.")
        components = analysis.get("components")
        if not isinstance(components, list) or not components:
            raise HTTPException(status_code=422, detail="There are no electrical findings to review.")
        indexes = [item.get("component_index") for item in components if isinstance(item, dict)]
        submitted = [item.component_index for item in request.findings]
        if (
            len(indexes) != len(components)
            or len(set(indexes)) != len(indexes)
            or len(set(submitted)) != len(submitted)
            or set(submitted) != set(indexes)
        ):
            raise HTTPException(status_code=422, detail="Review every current component exactly once.")
        by_index = {item["component_index"]: item for item in components}
        for item in request.findings:
            if item.component_type not in COMPONENT_TYPES:
                raise HTTPException(status_code=422, detail="Unknown electrical component type.")
            original = by_index[item.component_index].get("component_type")
            if item.decision == "confirmed" and item.component_type != original:
                raise HTTPException(status_code=422, detail="Confirmed component types must match the analysis.")
            if item.decision == "corrected" and item.component_type == original:
                raise HTTPException(status_code=422, detail="Corrected component types must differ from the analysis.")
        review = {
            "analyzed_at": request.analyzed_at,
            "reviewed_at": utc_now().isoformat(),
            "reviewed_by": str(current_user.id),
            "findings": [
                {
                    "component_index": item.component_index,
                    "decision": item.decision,
                    "component_type": item.component_type,
                    "note": item.note.strip(),
                }
                for item in request.findings
            ],
        }
        details["electrical_panel_review"] = review
        inspection.report_details = details
        inspection.updated_at = utc_now()
        self.repository.update(inspection)
        self._create_report_version(inspection, details, "DRAFT", current_user)
        self.db.commit()
        return review

    _LOW_CONFIDENCE_THRESHOLD = 0.65

    def _derive_findings(
        self,
        report_details: dict,
        *,
        application_type: str | None = None,
        customer_id: UUID | None = None,
        asset_name: str | None = None,
    ) -> list[dict]:
        """Build findings and attach active ST-030 recommendation options.

        The effective failure mode/severity includes engineer overrides. The
        existing defect_classes master remains the source of AI keys and labels;
        application scope is stored on each recommendation-library entry.
        """
        from app.modules.recommendation_library.service import RecommendationLibraryService
        from app.modules.severity_configuration.models import DefectClass

        defect_cfg = self._load_defect_config()
        recommendation_service = RecommendationLibraryService(self.db)
        saved: dict[int, dict] = {
            int(row["panel_index"]): row
            for row in (report_details.get("findings_review") or [])
            if isinstance(row, dict) and row.get("panel_index") is not None
        }

        def enrich_finding(base: dict, source: dict, previous: dict) -> dict:
            base["thermal_classification"] = thermal_classification_summary(
                source.get("thermal_classification"),
                context=report_details.get("thermal_context"),
            )
            ai_key = (base.get("defect_class") or "").strip().lower()
            effective_key = (
                previous.get("override_defect_class") or ai_key
            ).strip().lower()
            effective_defect = self.db.scalar(
                select(DefectClass).where(
                    func.lower(DefectClass.ai_key) == effective_key,
                    DefectClass.is_active.is_(True),
                )
            ) if effective_key else None

            # ST-030: application mapping decides whether this AI class belongs
            # to this application and may override its display label/default severity.
            application_defect_info = None
            if effective_defect is not None and application_type:
                try:
                    application_defect_info = recommendation_service.get_application_defect_info(
                        application_type=application_type,
                        defect_class_id=effective_defect.id,
                        require_recommendable=False,
                    )
                except HTTPException:
                    application_defect_info = None

            application_default_severity = (
                application_defect_info.get("default_severity")
                if application_defect_info else base.get("severity")
            ) or ""
            effective_severity = (
                previous.get("override_severity") or application_default_severity
            ).strip()
            effective_failure_label = (
                application_defect_info.get("display_label")
                if application_defect_info else
                (effective_defect.display_label if effective_defect else effective_key)
            )

            values = {
                "asset_name": asset_name or "",
                "failure_mode": effective_failure_label,
                "severity": effective_severity,
                "min_temp": source.get("min_temp"),
                "avg_temp": source.get("avg_temp"),
                "max_temp": source.get("max_temp"),
                "delta_t": source.get("delta_t", source.get("delta_T")),
                "delta_t_validated": source.get("delta_t_validated") is True,
            }
            options = recommendation_service.resolve_options_for_finding(
                application_type=application_type or "",
                defect_class_id=effective_defect.id if effective_defect else None,
                severity=effective_severity,
                customer_id=customer_id,
                values=values,
            )
            selected = previous.get("recommendation_selection")
            selected_id = selected.get("recommendation_id") if isinstance(selected, dict) else None
            selected_version = selected.get("recommendation_version") if isinstance(selected, dict) else None
            matching_selected = next(
                (
                    option for option in options
                    if str(option["id"]) == str(selected_id)
                    and option["version"] == selected_version
                    and option["is_ready"]
                ),
                None,
            )

            base.update({
                "severity": application_default_severity or base.get("severity"),
                "effective_failure_mode": effective_key or None,
                "effective_failure_label": effective_failure_label or None,
                "effective_defect_class_id": effective_defect.id if effective_defect else None,
                "effective_severity": effective_severity or None,
                # The application mapping marks non-actionable classifications
                # (such as Solar `normal`). Unknown/unmapped classes fail closed.
                # Fail closed when the application/failure-mode mapping is
                # missing. Non-actionable classes are exempt only when the
                # application mapping explicitly sets is_recommendable=false.
                "recommendation_required": (
                    bool(application_defect_info.get("is_recommendable", True))
                    if application_defect_info is not None
                    else True
                ),
                "recommendation_options": options,
                "selected_recommendation_id": selected_id,
                "selected_recommendation": selected,
                "selected_recommendation_is_current": matching_selected is not None,
                # Private in-process context; Pydantic response schemas ignore it.
                "_recommendation_context_values": values,
            })
            return base

        findings: list[dict] = []
        for panel in (report_details.get("panels") or []):
            if not isinstance(panel, dict):
                continue
            index = int(panel.get("panel_index", 0))
            defect_key = (panel.get("defect_class") or "").strip().lower()
            confidence = panel.get("confidence")
            default_severity = defect_cfg.get(defect_key, {}).get("severity") if defect_key else None
            previous = saved.get(index, {})
            finding = {
                "panel_index": index,
                "defect_class": defect_key or None,
                "confidence": confidence,
                "severity": default_severity,
                "low_confidence": confidence is not None and confidence < self._LOW_CONFIDENCE_THRESHOLD,
                "min_temp": panel.get("min_temp"),
                "avg_temp": panel.get("avg_temp"),
                "max_temp": panel.get("max_temp"),
                "hotspot_image": panel.get("hotspot_image"),
                "review_decision": previous.get("review_decision"),
                "override_defect_class": previous.get("override_defect_class"),
                "override_severity": previous.get("override_severity"),
                "review_note": previous.get("review_note") or "",
            }
            findings.append(enrich_finding(finding, panel, previous))

        if not findings:
            classification = report_details.get("image_classification")
            if isinstance(classification, dict) and classification.get("defect_class"):
                defect_key = str(classification.get("defect_class") or "").strip().lower()
                confidence = classification.get("confidence")
                default_severity = defect_cfg.get(defect_key, {}).get("severity")
                previous = saved.get(0, {})
                finding = {
                    "panel_index": 0,
                    "defect_class": defect_key or None,
                    "confidence": confidence,
                    "severity": default_severity,
                    "low_confidence": confidence is not None and confidence < self._LOW_CONFIDENCE_THRESHOLD,
                    "min_temp": None,
                    "avg_temp": None,
                    "max_temp": None,
                    "hotspot_image": None,
                    "review_decision": previous.get("review_decision"),
                    "override_defect_class": previous.get("override_defect_class"),
                    "override_severity": previous.get("override_severity"),
                    "review_note": previous.get("review_note") or "",
                }
                findings.append(enrich_finding(finding, {}, previous))

        return findings

    def _findings_can_proceed(self, findings: list[dict]) -> bool:
        """Require a final review decision and an approved selection when actionable."""
        if not findings:
            return False
        for finding in findings:
            decision = finding.get("review_decision")
            if decision not in {"confirmed", "edited", "rejected"}:
                return False

            # ANOM-06: a low-confidence finding must be manually classified
            # through the Edit flow, or explicitly rejected as a false positive.
            if finding.get("low_confidence") and decision != "rejected":
                if (
                    decision != "edited"
                    or not finding.get("override_defect_class")
                    or not finding.get("override_severity")
                ):
                    return False

            if decision in {"confirmed", "edited"} and finding.get("recommendation_required", True):
                if not finding.get("selected_recommendation"):
                    return False
                if not finding.get("selected_recommendation_is_current"):
                    return False
        return True

    def _inspection_customer_id(self, inspection: Inspection) -> UUID | None:
        ticket = self.db.get(Ticket, inspection.ticket_id)
        return ticket.client_id if ticket else None

    def _assert_recommendations_ready_for_submission(
        self,
        inspection: Inspection,
        report_details: dict,
    ) -> None:
        joint_analysis = (inspection.report_details or {}).get("joint_analysis")
        if joint_analysis:
            joint_review = (inspection.report_details or {}).get("joint_review")
            analyzed_at = (inspection.report_details or {}).get("analyzed_at")
            if not isinstance(joint_review, dict) or joint_review.get("analyzed_at") != analyzed_at:
                raise HTTPException(
                    status_code=409,
                    detail="Complete the joint findings review (confirm or reject each joint) before submitting.",
                )
        electrical_analysis = (inspection.report_details or {}).get("electrical_panel_analysis")
        if isinstance(electrical_analysis, dict):
            review = (inspection.report_details or {}).get("electrical_panel_review")
            components = electrical_analysis.get("components")
            reviewed = review.get("findings") if isinstance(review, dict) else None
            expected = {
                item.get("component_index")
                for item in components or []
                if isinstance(item, dict)
            }
            received = {
                item.get("component_index")
                for item in reviewed or []
                if isinstance(item, dict)
            }
            stale_review = (
                not isinstance(review, dict)
                or review.get("analyzed_at")
                != (inspection.report_details or {}).get("analyzed_at")
            )
            if (
                stale_review
                or not expected
                or received != expected
                or len(reviewed or []) != len(expected)
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Review every electrical component classification before submitting the report.",
                )
        if joint_analysis:
            # Joint findings are validated by the joint review check above; the
            # solar panel recommendation-library gate does not apply to them.
            return
        if not report_details.get("recommendation_library_enforced"):
            return
        asset_name, _ = self._asset_name_code(inspection.asset_id)
        findings = self._derive_findings(
            report_details,
            application_type=inspection.application_type,
            customer_id=self._inspection_customer_id(inspection),
            asset_name=asset_name,
        )
        if not self._findings_can_proceed(findings):
            missing = [
                row["panel_index"]
                for row in findings
                if row.get("review_decision") not in {"confirmed", "edited", "rejected"}
                or (
                    row.get("low_confidence")
                    and row.get("review_decision") != "rejected"
                    and (
                        row.get("review_decision") != "edited"
                        or not row.get("override_defect_class")
                        or not row.get("override_severity")
                    )
                )
                or (
                    row.get("review_decision") in {"confirmed", "edited"}
                    and row.get("recommendation_required", True)
                    and not row.get("selected_recommendation_is_current")
                )
            ]
            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        "Report submission is blocked. Review every finding and "
                        "select a current active approved recommendation for each "
                        "confirmed/edited finding."
                    ),
                    "panel_indexes_requiring_attention": missing,
                },
            )

    def _normalize_defect_key(self, value: str | None, defect_cfg: dict) -> str | None:
        """Map a model key or a display label onto the configured defect key."""
        if value is None:
            return None
        raw = str(value).strip().lower()
        if not raw:
            return None
        if raw in defect_cfg:
            return raw
        compact = raw.replace("/", " ").replace("-", " ").replace("_", " ")
        compact = "_".join(part for part in compact.split() if part)
        if compact in defect_cfg:
            return compact
        for key, cfg in defect_cfg.items():
            if str(cfg.get("label", "")).strip().lower() == raw:
                return key
        return compact or raw

    def _effective_reviewed_class(
        self,
        review: dict,
        ai_class: str | None,
        defect_cfg: dict,
    ) -> str | None:
        """
        Class that should appear after this decision.

        confirmed keeps the model class unless an override was saved with it.
        edited uses the engineer's override.
        rejected is a false positive, so the panel is Normal.
        """
        decision = review.get("review_decision")
        ai_key = self._normalize_defect_key(ai_class, defect_cfg)
        if decision == "rejected":
            return "normal"
        if decision == "edited":
            override = self._normalize_defect_key(review.get("override_defect_class"), defect_cfg)
            return override or ai_key
        if decision == "confirmed":
            override = self._normalize_defect_key(review.get("override_defect_class"), defect_cfg)
            return override or ai_key
        return ai_key

    def _apply_reviewed_classification(self, report_details: dict) -> dict:
        """
        Copy the engineer's findings decisions onto the classification that
        QC, admin review, and the PDF read.

        The original model output is kept on ai_defect_class / ai_confidence /
        ai_probabilities so a later confirm-without-edit can restore it.
        Decisions are idempotent: applying twice does not drift the result.
        """
        if not isinstance(report_details, dict):
            return report_details

        reviews = [
            r for r in (report_details.get("findings_review") or [])
            if isinstance(r, dict)
            and r.get("panel_index") is not None
            and r.get("review_decision") in {"confirmed", "edited", "rejected"}
        ]
        if not reviews:
            return report_details

        defect_cfg = self._load_defect_config()
        review_by_idx = {int(r["panel_index"]): r for r in reviews}
        rd = dict(report_details)

        # (class, confidence, "model" | "engineer_review")
        reviewed: list[tuple[str, float | None, str]] = []

        panels_in = rd.get("panels") or []
        if isinstance(panels_in, list) and panels_in:
            new_panels = []
            for panel in panels_in:
                if not isinstance(panel, dict):
                    new_panels.append(panel)
                    continue
                panel = dict(panel)
                idx = int(panel.get("panel_index", 0))
                review = review_by_idx.get(idx)
                ai_class = panel.get("ai_defect_class") or panel.get("defect_class")
                ai_conf = panel.get("ai_confidence") if panel.get("ai_defect_class") else panel.get("confidence")
                if review is None:
                    key = self._normalize_defect_key(panel.get("defect_class"), defect_cfg)
                    if key:
                        reviewed.append((key, panel.get("confidence"), "model"))
                    new_panels.append(panel)
                    continue

                if "ai_defect_class" not in panel and panel.get("defect_class"):
                    panel["ai_defect_class"] = panel.get("defect_class")
                    panel["ai_confidence"] = panel.get("confidence")
                    ai_class = panel["ai_defect_class"]
                    ai_conf = panel["ai_confidence"]

                effective = self._effective_reviewed_class(review, ai_class, defect_cfg)
                ai_key = self._normalize_defect_key(ai_class, defect_cfg)
                if effective:
                    panel["defect_class"] = effective
                    severity = review.get("override_severity") or defect_cfg.get(effective, {}).get("severity")
                    if severity:
                        panel["severity"] = severity
                    if effective != ai_key:
                        panel["confidence"] = 1.0
                        panel["classification_source"] = "engineer_review"
                        reviewed.append((effective, 1.0, "engineer_review"))
                    else:
                        if ai_conf is not None:
                            panel["confidence"] = ai_conf
                        panel.pop("classification_source", None)
                        reviewed.append((effective, panel.get("confidence"), "model"))
                new_panels.append(panel)
            rd["panels"] = new_panels
        else:
            review = review_by_idx.get(0) or next(iter(review_by_idx.values()), None)
            cls = rd.get("image_classification") if isinstance(rd.get("image_classification"), dict) else {}
            ai_class = (cls or {}).get("ai_defect_class") or (cls or {}).get("defect_class")
            ai_conf = (cls or {}).get("ai_confidence") if (cls or {}).get("ai_defect_class") else (cls or {}).get("confidence")
            if review is not None:
                effective = self._effective_reviewed_class(review, ai_class, defect_cfg)
                ai_key = self._normalize_defect_key(ai_class, defect_cfg)
                if effective:
                    source = "engineer_review" if effective != ai_key else "model"
                    conf = 1.0 if source == "engineer_review" else ai_conf
                    reviewed.append((effective, conf, source))

        if not reviewed:
            return rd

        def _rank(defect_class: str) -> int:
            try:
                return int(defect_cfg.get(defect_class, {}).get("rank", 99))
            except (TypeError, ValueError):
                return 99

        winning_class = min(
            reviewed,
            key=lambda item: (_rank(item[0]), -(item[1] or 0)),
        )[0]

        cls = rd.get("image_classification")
        cls = dict(cls) if isinstance(cls, dict) else {}
        if "ai_defect_class" not in cls and cls.get("defect_class"):
            cls["ai_defect_class"] = cls.get("defect_class")
            cls["ai_confidence"] = cls.get("confidence")
            if isinstance(cls.get("probabilities"), dict):
                cls["ai_probabilities"] = cls.get("probabilities")

        ai_overall = self._normalize_defect_key(cls.get("ai_defect_class") or cls.get("defect_class"), defect_cfg)
        cls["defect_class"] = winning_class

        if winning_class != ai_overall:
            model_confs = [
                conf for defect_class, conf, source in reviewed
                if defect_class == winning_class and source == "model" and conf is not None
            ]
            confidence = max(model_confs) if model_confs else 1.0
            probs = cls.get("ai_probabilities") if isinstance(cls.get("ai_probabilities"), dict) else cls.get("probabilities")
            keys = list(probs.keys()) if isinstance(probs, dict) and probs else list(defect_cfg.keys())
            if winning_class not in keys:
                keys.append(winning_class)
            cls["confidence"] = confidence
            cls["probabilities"] = {
                key: (confidence if key == winning_class else 0.0) for key in keys
            }
            cls["classification_source"] = "engineer_review"
        else:
            if cls.get("ai_confidence") is not None:
                cls["confidence"] = cls["ai_confidence"]
            if isinstance(cls.get("ai_probabilities"), dict):
                cls["probabilities"] = cls["ai_probabilities"]
            cls.pop("classification_source", None)

        rd["image_classification"] = cls

        # Keep an auto-selected recommendation in step with the reviewed class.
        # Leave text the engineer wrote themselves alone.
        known_actions = {
            str(cfg.get("action") or "").strip()
            for cfg in defect_cfg.values()
            if str(cfg.get("action") or "").strip()
        }
        new_action = str(defect_cfg.get(winning_class, {}).get("action") or "").strip()
        current_rec = str(rd.get("recommendation") or "").strip()
        if new_action and (not current_rec or current_rec in known_actions):
            rd["recommendation"] = new_action

        return rd

    def get_findings(self, inspection_id: UUID):
        """Return AI findings, engineer decisions and matching ST-030 options."""
        from app.modules.inspections.schemas import FindingsReviewResponse, FindingResponse
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        asset_name, _ = self._asset_name_code(inspection.asset_id)
        findings = self._derive_findings(
            inspection.report_details or {},
            application_type=inspection.application_type,
            customer_id=self._inspection_customer_id(inspection),
            asset_name=asset_name,
        )
        return FindingsReviewResponse(
            inspection_id=inspection.id,
            findings=[FindingResponse(**row) for row in findings],
            all_reviewed=all(row.get("review_decision") is not None for row in findings),
            can_proceed=self._findings_can_proceed(findings),
        )

    def submit_findings_review(self, inspection_id: UUID, request, current_user: User):
        """Persist classification decisions and selected approved recommendation versions."""
        """
        POST /api/inspections/{id}/findings/review
        Saves engineer decisions into report_details.findings_review and
        copies the reviewed class onto panels and image_classification so
        QC and admin review show the same result.
        """
        from datetime import datetime as dt
        from app.modules.recommendation_library.service import RecommendationLibraryService
        from app.modules.severity_configuration.models import DefectClass
        from app.modules.inspections.schemas import FindingsReviewResponse, FindingResponse

        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        report_details = inspection.report_details or {}
        existing_reviews: dict[int, dict] = {
            int(row["panel_index"]): row
            for row in (report_details.get("findings_review") or [])
            if isinstance(row, dict) and row.get("panel_index") is not None
        }
        asset_name, _ = self._asset_name_code(inspection.asset_id)
        customer_id = self._inspection_customer_id(inspection)
        initial_findings = self._derive_findings(
            report_details,
            application_type=inspection.application_type,
            customer_id=customer_id,
            asset_name=asset_name,
        )
        finding_map = {row["panel_index"]: row for row in initial_findings}
        recommendation_service = RecommendationLibraryService(self.db)

        for item in request.findings:
            base = finding_map.get(item.panel_index)
            if base is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"Finding panel_index {item.panel_index} does not exist for this inspection.",
                )

            previous = existing_reviews.get(item.panel_index, {})
            supplied_fields = item.model_fields_set
            override_defect_class = (
                item.override_defect_class
                if "override_defect_class" in supplied_fields
                else previous.get("override_defect_class")
            )
            override_severity = (
                item.override_severity
                if "override_severity" in supplied_fields
                else previous.get("override_severity")
            )
            decision = item.review_decision

            if base.get("low_confidence") and decision in {"confirmed", "edited"}:
                if (
                    decision != "edited"
                    or not override_defect_class
                    or not override_severity
                ):
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            "This finding has low AI confidence. Use Edit to manually "
                            "classify both the failure mode and severity before confirming."
                        ),
                    )
            review_note = (
                item.review_note
                if "review_note" in supplied_fields
                else previous.get("review_note")
            )
            effective_key = (
                override_defect_class
                if override_defect_class is not None
                else base.get("effective_failure_mode")
            )
            effective_defect = self.db.scalar(
                select(DefectClass).where(
                    func.lower(DefectClass.ai_key) == str(effective_key or "").strip().lower(),
                    DefectClass.is_active.is_(True),
                )
            ) if effective_key else None

            recommendation_selection = None
            # Determine actionability from the application-specific mapping.
            # Normal remains non-actionable, but may carry optional Advisory
            # routine-monitoring guidance from the same approved library.
            application_defect_info = None
            if effective_defect is not None:
                try:
                    application_defect_info = recommendation_service.get_application_defect_info(
                        application_type=inspection.application_type,
                        defect_class_id=effective_defect.id,
                        require_recommendable=False,
                    )
                except HTTPException as exc:
                    if decision in {"confirmed", "edited"}:
                        raise HTTPException(
                            status_code=422,
                            detail=(
                                "The selected failure mode is not configured for "
                                "this inspection application."
                            ),
                        ) from exc

            effective_severity = (
                override_severity
                if override_severity is not None
                else (
                    application_defect_info.get("default_severity")
                    if application_defect_info is not None
                    else base.get("effective_severity")
                )
            )
            recommendation_required = (
                True
                if application_defect_info is None
                else bool(application_defect_info.get("is_recommendable", True))
            )
            is_normal_class = bool(
                effective_defect
                and (effective_defect.ai_key or "").strip().lower() == "normal"
            )
            normal_guidance_allowed = bool(
                is_normal_class
                and application_defect_info is not None
                and application_defect_info.get("is_recommendable") is False
            )

            if normal_guidance_allowed and str(effective_severity or "").strip().lower() != "advisory":
                raise HTTPException(
                    status_code=422,
                    detail="Normal-condition guidance can only use Advisory severity.",
                )

            # A Normal + Advisory entry is optional guidance, not a required
            # corrective action. If configured, it can be selected or defaulted.
            recommendation_supported = recommendation_required or normal_guidance_allowed

            if (
                decision in {"confirmed", "edited"}
                and not recommendation_supported
                and item.recommendation_id
            ):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "This application classification is non-actionable and "
                        "does not support an approved recommendation."
                    ),
                )

            if (
                decision in {"confirmed", "edited"}
                and recommendation_supported
                and effective_defect is not None
                and effective_severity
            ):
                context_values = dict(base.get("_recommendation_context_values") or {})
                context_values["failure_mode"] = (
                    application_defect_info.get("display_label")
                    if application_defect_info else effective_defect.display_label
                )
                context_values["severity"] = effective_severity

                explicitly_supplied = "recommendation_id" in item.model_fields_set
                recommendation_id = item.recommendation_id if explicitly_supplied else None
                expected_version = item.recommendation_version if explicitly_supplied else None

                if not explicitly_supplied:
                    old_selection = previous.get("recommendation_selection")
                    if isinstance(old_selection, dict) and old_selection.get("recommendation_id"):
                        recommendation_id = UUID(str(old_selection["recommendation_id"]))
                        expected_version = old_selection.get("recommendation_version")
                    else:
                        options = recommendation_service.resolve_options_for_finding(
                            application_type=inspection.application_type,
                            defect_class_id=effective_defect.id,
                            severity=effective_severity,
                            customer_id=customer_id,
                            values=context_values,
                        )
                        default_option = self._ready_library_choice(options)
                        if default_option:
                            recommendation_id = default_option["id"]
                            expected_version = default_option["version"]

                if recommendation_id is not None:
                    try:
                        recommendation_selection = recommendation_service.validate_and_snapshot_selection(
                            recommendation_id=recommendation_id,
                            expected_version=expected_version,
                            application_type=inspection.application_type,
                            defect_class_id=effective_defect.id,
                            severity=effective_severity,
                            customer_id=customer_id,
                            values=context_values,
                            current_user=current_user,
                        )
                    except HTTPException:
                        # A stale previous selection is cleared and shown as
                        # requiring a fresh choice. An explicitly submitted
                        # invalid selection is returned to the caller.
                        if explicitly_supplied:
                            raise
                        recommendation_selection = None
            
            existing_reviews[item.panel_index] = {
                "panel_index": item.panel_index,
                "review_decision": decision,
                "override_defect_class": override_defect_class,
                "override_severity": override_severity,
                "review_note": review_note or "",
                "recommendation_required": recommendation_required,
                "recommendation_selection": recommendation_selection,
                "reviewed_by": str(current_user.id),
                "reviewed_at": utc_now().isoformat(),
            }

        updated_details = {
            **report_details,
            "findings_review": list(existing_reviews.values()),

            # ST-030: Enable the new panel-wise Recommendation Library workflow.
            "recommendation_library_enforced": True,
        }

        inspection.report_details = updated_details
        inspection.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(inspection)

        findings = self._derive_findings(
            updated_details,
            application_type=inspection.application_type,
            customer_id=customer_id,
            asset_name=asset_name,
        )
        return FindingsReviewResponse(
            inspection_id=inspection.id,
            findings=[FindingResponse(**row) for row in findings],
            all_reviewed=all(row.get("review_decision") is not None for row in findings),
            can_proceed=self._findings_can_proceed(findings),
        )

    # ── Workbench list ────────────────────────────────────────────────────────

    _WORKBENCH_STATUSES = [
        "ANALYSIS_COMPLETED",
        "ANALYSIS_COMPLETE",
        "DRAFT",
        "PENDING_ADMIN_REVIEW",
        "APPROVED",
        "REJECTED",
        "COMPLETED",
        "SUBMITTED",
    ]

    def get_workbench_list(self, current_user: User | None = None) -> list[InspectionSummaryResponse]:
        from sqlalchemy import select
        # REPT-07: customers only see their own company's shared reports.
        visible_ticket_ids = self._customer_visible_ticket_ids(current_user)
        # Select only lightweight columns — exclude report_details (large JSON blob)
        # to avoid MySQL sort-buffer OOM when ORDER BY is applied on a remote server.
        stmt = (
            select(
                Inspection.id,
                Inspection.inspection_number,
                Inspection.ticket_id,
                Inspection.asset_id,
                Inspection.application_type,
                Inspection.status,
                Inspection.created_at,
                Inspection.updated_at,
                Inspection.severity_profile_id,
                Inspection.severity_profile_assigned_at,
                Inspection.severity_profile_assigned_by,
                Inspection.severity_profile_snapshot["name"]
                .as_string()
                .label("severity_profile_name"),
            )
            .where(
                Inspection.status.in_(["PENDING_ADMIN_REVIEW", "APPROVED"]),
                Inspection.is_deleted.is_(False),
            )
            .order_by(Inspection.created_at.desc())
        )
        if current_user is not None:
            from app.core.access import is_data_unrestricted, allowed_client_ids, allowed_site_ids
            if not is_data_unrestricted(self.db, current_user):
                permitted_sites = set()
                for client_id in allowed_client_ids(self.db, current_user):
                    permitted_sites.update(allowed_site_ids(self.db, current_user, client_id))
                stmt = stmt.join(Ticket, Ticket.id == Inspection.ticket_id).where(Ticket.site_id.in_(permitted_sites))
        rows = self.db.execute(stmt).all()
        ticket_ids = {row.ticket_id for row in rows}
        tickets = (
            self.db.scalars(select(Ticket).where(Ticket.id.in_(ticket_ids))).all()
            if ticket_ids else []
        )
        ticket_by_id = {ticket.id: ticket for ticket in tickets}
        results = []
        for row in rows:
            name, code = self._asset_name_code(row.asset_id)
            ticket = ticket_by_id.get(row.ticket_id)
            results.append(InspectionSummaryResponse(
                id=row.id,
                inspection_number=row.inspection_number,
                ticket_id=row.ticket_id,
                ticket_number=ticket.ticket_number if ticket else None,
                ticket_title=ticket.title if ticket else None,
                client_name=self._resolve_client_name(ticket.client_id) if ticket else None,
                site_name=self._resolve_site_name(ticket.site_id) if ticket else None,
                asset_id=row.asset_id,
                asset_name=name,
                asset_code=code,
                application_type=row.application_type,
                status=row.status,
                created_at=row.created_at,
                updated_at=row.updated_at,
                severity_profile_id=row.severity_profile_id,
                severity_profile_name=row.severity_profile_name,
                severity_profile_assigned_at=(
                    row.severity_profile_assigned_at
                ),
                severity_profile_assigned_by=(
                    row.severity_profile_assigned_by
                ),
                ))
        if visible_ticket_ids is not None:
            results = [
                r for r in results
                if r.status == "APPROVED" and r.ticket_id in visible_ticket_ids
            ]
        return results

    def _acknowledgement_fields(
        self, ticket, user: User | None, is_customer: bool
    ) -> dict:
        if ticket is None:
            return {}
        from app.modules.tickets.report_lifecycle_service import is_site_customer
        ack = TicketRepository.get_acknowledgement(self.db, ticket.id)
        return {
            "acknowledged_by_name": ack.user_name if ack else None,
            "acknowledged_at": to_timezone(ack.acknowledged_at, "UTC") if ack else None,
            "can_acknowledge": (
                ack is None
                and is_customer
                and is_site_customer(user, ticket, self.db)
                and (ticket.status or "").strip().upper()
                == "AWAITING_CUSTOMER_ACKNOWLEDGEMENT"
            ),
        }

    # ── REPT-07 (Option B): pending site re-visit ────────────────────────────

    def _assert_image_change_allowed(self, inspection: Inspection) -> None:
        """A report returned to draft keeps its image and its analysis."""
        status = (inspection.status or "").strip().upper()
        details = inspection.report_details or {}
        if status == "DRAFT" and details.get("rejection_type") == "draft":
            raise HTTPException(
                status_code=409,
                detail=(
                    "This report was returned to draft. Update Findings and QC only. "
                    "Do not replace the image or run analysis again."
                ),
            )

    def _assert_no_pending_revisit(self, inspection: Inspection) -> None:
        from app.modules.tickets.revisit_service import (
            REVISIT_REQUIRED_MESSAGE,
            revisit_pending,
        )
        ticket = self.db.get(Ticket, inspection.ticket_id)
        if revisit_pending(self.db, ticket):
            raise HTTPException(status_code=409, detail=REVISIT_REQUIRED_MESSAGE)

    # ── REPT-07: customers see only APPROVED, shared reports of their company ──

    def _is_customer(self, current_user: User | None) -> bool:
        if current_user is None or not current_user.role_id:
            return False
        from app.common.utils import normalize_name
        from app.modules.roles.repository import RoleRepository
        role = RoleRepository(self.db).get_by_id(current_user.role_id)
        return bool(
            role and not role.is_deleted and normalize_name(role.name) == "CUSTOMER"
        )

    def _customer_visible_ticket_ids(self, current_user: User | None) -> set | None:
        """None for non-customers (no restriction), else their company's shared ticket ids."""
        if not self._is_customer(current_user):
            return None
        
        from app.core.access import allowed_client_ids, allowed_site_ids
        client_ids = allowed_client_ids(self.db, current_user)
        permitted_sites = set()
        for client_id in client_ids:
            permitted_sites.update(allowed_site_ids(self.db, current_user, client_id))
        if not permitted_sites:
            return set()
        return set(
            self.db.scalars(
                select(Ticket.id).where(
                    Ticket.client_id.in_(client_ids),
                    Ticket.site_id.in_(permitted_sites),
                    Ticket.is_deleted.is_(False),
                    Ticket.status.in_(REPORT_SHARED_STATUSES),
                )
            ).all()
        )

    def assert_report_visible(self, inspection_id: UUID, current_user: User | None) -> None:
        """404 (not 403) for a customer's hidden report, so its id is not confirmed. No-op for staff."""
        visible = self._customer_visible_ticket_ids(current_user)
        if visible is None:
            return
        inspection = self.repository.get_by_id(inspection_id)
        if (
            inspection is None
            or inspection.status != "APPROVED"
            or inspection.ticket_id not in visible
        ):
            raise HTTPException(status_code=404, detail="Inspection not found.")

    def get_customer_findings_export(
        self, inspection_id: UUID, current_user: User,
    ) -> tuple[Inspection, list[FindingExportRow]]:
        from app.core.access import allowed_client_ids, assert_site_visible, is_data_unrestricted
        from app.core.exceptions import SiteNotFoundException

        if not self._is_customer(current_user):
            raise HTTPException(status_code=403, detail="Customer access is required.")
        # A customer export requires an assigned client/site scope.
        if is_data_unrestricted(self.db, current_user):
            raise HTTPException(status_code=404, detail="Inspection not found.")

        inspection = self.repository.get_by_id(inspection_id)
        if inspection is None or inspection.status != "APPROVED":
            raise HTTPException(status_code=404, detail="Inspection not found.")

        ticket = self.db.get(Ticket, inspection.ticket_id)
        if (
            ticket is None
            or ticket.is_deleted
            or ticket.status not in REPORT_SHARED_STATUSES
            or ticket.client_id not in allowed_client_ids(self.db, current_user)
        ):
            raise HTTPException(status_code=404, detail="Inspection not found.")
        client = self.db.get(Client, ticket.client_id)
        if client is None or client.is_deleted:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        try:
            assert_site_visible(self.db, current_user, ticket.client_id, ticket.site_id)
        except SiteNotFoundException:
            raise HTTPException(status_code=404, detail="Inspection not found.") from None

        asset = self.db.get(Asset, inspection.asset_id)
        if asset is None or asset.site_id != ticket.site_id:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        # Prefer the same approved snapshot identified by the report access log.
        # Reports created before snapshot support fall back to approved details.
        snapshot = self.db.scalar(
            select(InspectionReportVersion.report_details)
            .where(
                InspectionReportVersion.inspection_id == inspection.id,
                InspectionReportVersion.version_status == "APPROVED",
            )
            .order_by(
                InspectionReportVersion.reviewed_at.desc(),
                InspectionReportVersion.version_number.desc(),
            )
            .limit(1)
        )
        rows = build_export_rows(
            snapshot if snapshot is not None else inspection.report_details,
            inspection_number=inspection.inspection_number,
            asset_id=inspection.asset_id,
            asset_code=asset.code,
            severity_defaults=self.finding_severity_defaults(),
        )
        return inspection, rows

    def finding_severity_defaults(self) -> dict[str, str]:
        severity_defaults = {
            key: config["severity"] for key, config in self._load_defect_config().items()
        }
        for key, (_, severity, _) in self._SEVERITY_RANK.items():
            if not severity_defaults.get(key):
                severity_defaults[key] = severity
        return severity_defaults

    # ── Workbench detail ──────────────────────────────────────────────────────

    def get_workbench_detail(self, inspection_id: UUID) -> InspectionResponse:
        from sqlalchemy import select
        inspection = self.db.scalar(
            select(Inspection).where(
                Inspection.id == inspection_id,
                Inspection.status.in_(self._WORKBENCH_STATUSES),
                Inspection.is_deleted.is_(False),
            )
        )
        if not inspection:
            raise HTTPException(
                status_code=404,
                detail="Inspection not found or not yet at Analysis Complete stage.",
            )
        return self._to_response(inspection, include_images=True)

    # ── Admin reports list ────────────────────────────────────────────────────

    def get_admin_reports(
        self,
        report_status: str | None = None,
        current_user: User | None = None,
    ):
        """
        Returns inspections for the admin review / completed reports tabs.
        report_status:
          None / "PENDING_ADMIN_REVIEW" → pending review queue
          "APPROVED"                    → completed / approved reports
          "ALL"                         → everything post-analysis
        """
        from sqlalchemy import func, select
        from app.modules.inspections.schemas import (
            AdminReportListItem,
            AdminReportListResponse,
        )

        status_up = (report_status or "").upper()
        if status_up == "ALL":
            statuses = self._WORKBENCH_STATUSES
        elif status_up == "APPROVED":
            statuses = ["APPROVED"]
        elif status_up == "REJECTED":
            statuses = ["REJECTED", "DRAFT"]
        else:
            statuses = ["PENDING_ADMIN_REVIEW"]

        stmt = (
            select(Inspection.id)
            .where(
                Inspection.status.in_(statuses),
                Inspection.is_deleted.is_(False),
            )
            # Use created_at as fallback when updated_at is NULL to avoid
            # MySQL sort errors on nullable columns.
            .order_by(
                func.coalesce(Inspection.updated_at, Inspection.created_at).desc()
            )
        )
        if current_user is not None:
            from app.core.access import is_data_unrestricted, allowed_client_ids, allowed_site_ids
            if not is_data_unrestricted(self.db, current_user):
                permitted_sites = set()
                for client_id in allowed_client_ids(self.db, current_user):
                    permitted_sites.update(allowed_site_ids(self.db, current_user, client_id))
                stmt = stmt.join(Ticket, Ticket.id == Inspection.ticket_id).where(Ticket.site_id.in_(permitted_sites))
        # Sort ids only: sorting full rows with large JSON columns
        # overflows MySQL's sort buffer (error 1038).
        ordered_ids = list(self.db.scalars(stmt).all())
        by_id = {
            insp.id: insp
            for insp in self.db.scalars(
                select(Inspection).where(Inspection.id.in_(ordered_ids))
            )
        }
        inspections = [by_id[insp_id] for insp_id in ordered_ids]

        items = []
        for insp in inspections:
            asset_name, asset_code = self._asset_name_code(insp.asset_id)

            # Resolve ticket number
            ticket = self.db.get(Ticket, insp.ticket_id)
            ticket_number = ticket.ticket_number if ticket else None

            # Resolve engineer name from report_details (uploaded_by not stored separately)
            rd = insp.report_details or {}
            engineer_name = rd.get("engineer_name") or rd.get("submitted_by") or None
            submitted_at  = insp.updated_at if insp.status == "PENDING_ADMIN_REVIEW" else None
            reviewed_at   = None
            if insp.status in ("APPROVED", "REJECTED", "DRAFT") and rd.get("approved_at"):
                try:
                    from datetime import datetime
                    reviewed_at = datetime.fromisoformat(rd["approved_at"])
                except Exception:
                    pass
            if insp.status in ("REJECTED", "DRAFT") and not reviewed_at and rd.get("rejected_at"):
                try:
                    from datetime import datetime
                    reviewed_at = datetime.fromisoformat(rd["rejected_at"])
                except Exception:
                    pass

            items.append(AdminReportListItem(
                id=insp.id,
                inspection_number=insp.inspection_number,
                ticket_id=insp.ticket_id,
                ticket_number=ticket_number,
                asset_id=insp.asset_id,
                asset_name=asset_name,
                asset_code=asset_code,
                application_type=insp.application_type,
                status=insp.status,
                engineer_name=engineer_name,
                submitted_at=submitted_at,
                reviewed_at=reviewed_at,
            ))

        return AdminReportListResponse(reports=items, total=len(items))

    # ── Customer approved reports list ────────────────────────────────────────

    def get_customer_reports(self, current_user: User):
        """
        Returns APPROVED inspections scoped to the current user's client_id.
        Used by the customer "My Reports" tab.
        """
        from sqlalchemy import select
        from app.modules.inspections.schemas import (
            CustomerReportListItem,
            CustomerReportListResponse,
        )
        

        user = self.db.get(User, current_user.id)
        is_customer = self._is_customer(current_user)

        from app.core.access import allowed_client_ids
        if is_customer and not allowed_client_ids(self.db, current_user):
            return CustomerReportListResponse(reports=[], total=0)

        # No ORDER BY in SQL: rows carry the large report_details JSON and a
        # server-side sort can hit MySQL "Out of sort memory".
        from app.core.access import is_data_unrestricted, allowed_client_ids, allowed_site_ids
        permitted_sites = set()
        if not is_data_unrestricted(self.db, current_user):
            for _cid in allowed_client_ids(self.db, current_user):
                permitted_sites.update(allowed_site_ids(self.db, current_user, _cid))
        stmt = (
            select(Inspection)
            .join(Ticket, Ticket.id == Inspection.ticket_id)
            .where(
                Inspection.status == "APPROVED",
                Inspection.is_deleted.is_(False),
                Ticket.is_deleted.is_(False),
            )
        )

        if not is_data_unrestricted(self.db, current_user):
            stmt = stmt.where(Ticket.site_id.in_(permitted_sites))

        # CUSTOMER may now have grants for more than one client.
        if is_customer:
            stmt = stmt.where(Ticket.client_id.in_(allowed_client_ids(self.db, current_user)))

        #Customers only see reports the admin has shared.
        if is_customer:
            stmt = stmt.where(
                Ticket.status.in_(REPORT_SHARED_STATUSES)
            )

        inspections = sorted(
            self.db.scalars(stmt).all(),
            key=lambda i: i.updated_at or i.created_at,
            reverse=True,
        )

        items = []
        for insp in inspections:
            asset_name, asset_code = self._asset_name_code(insp.asset_id)
            ticket = self.db.get(Ticket, insp.ticket_id)
            ticket_number = ticket.ticket_number if ticket else None

            rd = insp.report_details or {}
            approved_at = None
            if rd.get("approved_at"):
                try:
                    from datetime import datetime
                    approved_at = datetime.fromisoformat(rd["approved_at"])
                except Exception:
                    pass

            items.append(CustomerReportListItem(
                id=insp.id,
                inspection_number=insp.inspection_number,
                ticket_id=insp.ticket_id,
                ticket_number=ticket_number,
                asset_id=insp.asset_id,
                asset_name=asset_name,
                asset_code=asset_code,
                application_type=insp.application_type,
                status=insp.status,
                approved_at=approved_at,
                ticket_title=ticket.title if ticket else None,
                ticket_status=ticket.status if ticket else None,
                customer_user_id=ticket.customer_user_id if ticket else None,
                report_shared_at=ticket.report_delivered_at if ticket else None,
                **self._acknowledgement_fields(ticket, user, is_customer),
            ))

        return CustomerReportListResponse(reports=items, total=len(items))

    # ── Apply report template to one inspection ──────────────────────────────

    def apply_report_template(
        self,
        inspection_id: UUID,
        report_template_id: UUID,
        current_user: User,
    ) -> InspectionResponse:
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        if inspection.status == "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="Cannot change the template of an approved inspection.",
            )

        template = self.db.get(ReportTemplate, report_template_id)
        if not template or template.is_deleted or not template.is_active:
            raise HTTPException(
                status_code=404,
                detail="Active report template not found.",
            )

        # Prevent using a client-specific template for another client's ticket.
        ticket = self.db.get(Ticket, inspection.ticket_id)
        if not ticket or ticket.is_deleted:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        if template.customer_id is not None and template.customer_id != ticket.client_id:
            raise HTTPException(
                status_code=403,
                detail="This report template is not available for this ticket's customer.",
            )

        inspection.report_template_id = report_template_id
        inspection.updated_at = utc_now()
        self.repository.update(inspection)
        self.db.commit()
        self.db.refresh(inspection)
        return self._to_response(inspection, include_images=True)

    # ── Ticket status sync helper ─────────────────────────────────────────────

    def _sync_ticket_from_inspections(self, ticket_id: UUID) -> bool:
        """Move the ticket only as far as every inspection has reached.

        One array with a photo does not make the ticket Image Uploaded.
        One submitted array does not make the ticket Pending Admin Review.
        """
        inspections = self.repository.get_by_ticket_id(ticket_id)
        if not inspections:
            return False

        def rank(status: str | None) -> int:
            key = (status or "").strip().upper().replace(" ", "_").replace("-", "_")
            if key in ("APPROVED",):
                return 4
            if key in ("PENDING_ADMIN_REVIEW", "SUBMITTED"):
                return 3
            if key in ("ANALYSIS_COMPLETED", "ANALYSIS_COMPLETE", "REPORT_DRAFTED"):
                return 2
            if key in ("IMAGE_UPLOADED", "IMAGES_UPLOADED"):
                return 1
            # A draft, a new capture, and a recapture all stay on Site Visited.
            return 0

        lowest = min(rank(item.status) for item in inspections)
        if lowest >= 4:
            new_status = self._TICKET_STATUS_APPROVED
        elif lowest >= 3:
            new_status = self._TICKET_STATUS_PENDING_REVIEW
        elif lowest >= 2:
            new_status = self._TICKET_STATUS_REPORT_DRAFTED
        elif lowest >= 1:
            new_status = self._TICKET_STATUS_IMAGES_UPLOADED
        else:
            new_status = "SITE_VISITED"

        from sqlalchemy import select
        from app.modules.tickets.models import Ticket as TicketModel

        ticket = self.db.scalar(
            select(TicketModel).where(
                TicketModel.id == ticket_id,
                TicketModel.is_deleted.is_(False),
            )
        )
        if ticket is None:
            return False
        current = (ticket.status or "").strip().upper().replace(" ", "_")
        adjustable = {
            "SITE_VISITED",
            "IMAGES_UPLOADED",
            "ANALYSIS_COMPLETE",
            "ANALYSIS_COMPLETED",
            "REPORT_DRAFTED",
            "REPORT_REJECTED",
            "PENDING_ADMIN_REVIEW",
            "APPROVED",
        }
        if current not in adjustable or current == new_status:
            return False
        ticket.status = new_status
        ticket.updated_at = utc_now()
        return True

    def _ticket_status_after_submit(self, ticket_id: UUID, submitted_inspection_id: UUID) -> str:
        """Keep the ticket with the engineer while any other array is still open."""
        open_statuses = {
            "PENDING",
            "IN_PROGRESS",
            "IMAGE_UPLOADED",
            "ANALYSIS_COMPLETED",
            "ANALYSIS_COMPLETE",
            "DRAFT",
        }
        for sibling in self.repository.get_by_ticket_id(ticket_id):
            if sibling.id == submitted_inspection_id:
                continue
            status = (sibling.status or "").strip().upper().replace(" ", "_").replace("-", "_")
            if status in open_statuses:
                return "SITE_VISITED"
        return self._TICKET_STATUS_PENDING_REVIEW

    def _sync_ticket_status(self, ticket_id: UUID, new_status: str) -> None:
        """
        Best-effort update of the ticket's status string.
        Uses the exact names stored in the ticket_statuses table.
        Never raises — inspection flow must not be blocked by ticket sync failures.
        """
        from sqlalchemy import select
        from app.modules.tickets.models import Ticket as TicketModel
        try:
            ticket = self.db.scalar(
                select(TicketModel).where(
                    TicketModel.id == ticket_id,
                    TicketModel.is_deleted.is_(False),
                )
            )
            if ticket and ticket.status != new_status:
                ticket.status = new_status
                ticket.updated_at = utc_now()
        except Exception:
            pass  # best-effort — never block inspection flow

    # ── Admin review (approve / reject) ──────────────────────────────────────

    def _reviewer_profile_name(self, user: User) -> str:
        """ST-120: only an Administrator or Technical Reviewer may sign the report."""
        from app.modules.roles.models import Role

        if not user.role_id:
            raise HTTPException(
                status_code=403,
                detail="Only an Administrator or Technical Reviewer can approve or reject a report.",
            )
        role = self.db.get(Role, user.role_id)
        if role is None or role.is_deleted:
            raise HTTPException(
                status_code=403,
                detail="Only an Administrator or Technical Reviewer can approve or reject a report.",
            )

        def role_key(name: str | None) -> str:
            return "".join(char for char in (name or "").upper() if char.isalnum())

        own_key = role_key(role.name)
        blocked = {
            "SITEENGINEER",
            "FIELDENGINEER",
            "PARTNER",
            "CUSTOMER",
            "AUDITOR",
            "AIMODELOPERATOR",
        }
        if own_key in blocked:
            raise HTTPException(
                status_code=403,
                detail="Only an Administrator or Technical Reviewer can approve or reject a report.",
            )

        keys = {own_key}
        current = role
        seen = {role.id}
        while current.parent_id and current.parent_id not in seen:
            parent = self.db.get(Role, current.parent_id)
            if parent is None or parent.is_deleted:
                break
            seen.add(parent.id)
            keys.add(role_key(parent.name))
            current = parent

        allowed = any(
            item in {"ADMIN", "SUPERADMIN"} or "REVIEWER" in item or "APPROVER" in item
            for item in keys
        )
        if not allowed:
            raise HTTPException(
                status_code=403,
                detail="Only an Administrator or Technical Reviewer can approve or reject a report.",
            )
        return role.name

    @staticmethod
    def _submitted_report_hash(report_details: dict | None) -> str:
        """SHA-256 of the submitted snapshot that the reviewer is signing."""
        import hashlib
        import json

        payload = json.dumps(
            report_details or {},
            sort_keys=True,
            default=str,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    # Ticket status names — must match exactly what is in the ticket_statuses table
    _TICKET_STATUS_IMAGES_UPLOADED   = "IMAGES_UPLOADED"
    _TICKET_STATUS_ANALYSIS_COMPLETE = "ANALYSIS_COMPLETE"
    _TICKET_STATUS_REPORT_DRAFTED    = "REPORT_DRAFTED"
    _TICKET_STATUS_PENDING_REVIEW    = "PENDING_ADMIN_REVIEW"
    _TICKET_STATUS_APPROVED          = "APPROVED"
    _TICKET_STATUS_REJECTED_DRAFT    = "REPORT_DRAFTED"        # Option A — engineer edits
    _TICKET_STATUS_REJECTED_RECAPTURE = "SITE_VISIT_SCHEDULED" # Option B — go back to scheduled

    def admin_review(
        self,
        inspection_id: UUID,
        action: str,
        remarks: str | None,
        current_user: User,
        rejection_type: str | None = None,
        section_comments: list[dict] | None = None,
        signature=None,
    ) -> InspectionResponse:
        """
        Admin approves or rejects a submitted inspection report.

        approve → status = APPROVED.
                  Records approver name, profile, timestamp, and the SHA-256
                  of the submitted report snapshot.

        reject  → remarks and a return target are both mandatory.

                  "draft"     → this inspection becomes DRAFT.
                                Findings and QC can be edited.
                                The image stays, and analysis is not run again.
                                The ticket follows every inspection and, for a
                                single inspection, returns to Report Drafted.

                  "recapture" → this inspection becomes PENDING.
                                The old image is cleared so a new one can be
                                uploaded and analysed.
                                The ticket returns to Ready for Inspection
                                (SITE_VISITED). It is not sent back to the
                                schedule, and it is not left on Images Uploaded
                                because the image has been removed.

                  report_details gets rejected_by / rejected_at /
                  rejection_remarks / rejection_type on both paths.
        """
        from app.core.access import has_permission, assert_site_visible
        if not has_permission(self.db, current_user, "INSPECTIONS_ADMIN_REVIEW"):
            raise HTTPException(status_code=403, detail="Report approval permission required")
        action = action.strip().lower()
        if action not in ("approve", "reject"):
            raise HTTPException(
                status_code=400,
                detail="action must be 'approve' or 'reject'.",
            )

        # Remarks are mandatory on rejection
        if action == "reject" and not (remarks and remarks.strip()):
            raise HTTPException(
                status_code=422,
                detail="Rejection remarks are required. Provide a reason so the engineer knows what to fix.",
            )

        # The reviewer must choose where a rejection goes. Do not assume draft.
        if action == "reject":
            rejection_type = (rejection_type or "").strip().lower()
            if rejection_type not in ("draft", "recapture"):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "Choose where this report goes back: "
                        "'draft' to edit Findings and QC, or "
                        "'recapture' to upload a new image."
                    ),
                )

        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        from app.modules.tickets.models import Ticket
        ticket = self.db.get(Ticket, inspection.ticket_id)
        if not ticket:
            raise HTTPException(status_code=404, detail="Ticket not found")
        assert_site_visible(self.db, current_user, ticket.client_id, ticket.site_id)

        if inspection.status != "PENDING_ADMIN_REVIEW":
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Inspection is '{inspection.status}'. "
                    "Only PENDING_ADMIN_REVIEW inspections can be reviewed."
                ),
            )

        reviewer_profile = self._reviewer_profile_name(current_user)

        from sqlalchemy import select
        submitted_version = self.db.scalar(
            select(InspectionReportVersion)
            .where(
                InspectionReportVersion.inspection_id == inspection_id,
                InspectionReportVersion.version_status == "SUBMITTED",
            )
            .order_by(
                InspectionReportVersion.submitted_at.desc(),
                InspectionReportVersion.version_number.desc(),
            )
            .limit(1)
        )
        # Older reports reached review without a SUBMITTED snapshot.
        # Record one from the report the reviewer is looking at.
        # created_by is required in the database, so use the engineer who
        # last saved the report, then the engineer assigned to the ticket.
        if not submitted_version:
            latest_version = self.db.scalar(
                select(InspectionReportVersion)
                .where(InspectionReportVersion.inspection_id == inspection_id)
                .order_by(InspectionReportVersion.version_number.desc())
                .limit(1)
            )
            author = None
            for author_id in (
                latest_version.created_by if latest_version else None,
                ticket.assigned_site_engineer_id,
                current_user.id,
            ):
                if not author_id:
                    continue
                author = self.db.get(User, author_id)
                if author is not None:
                    break
            submitted_version = self._create_report_version(
                inspection,
                inspection.report_details if isinstance(inspection.report_details, dict) else {},
                "SUBMITTED",
                author,
            )

        # The person who prepared or submitted the report cannot sign it off.
        if action == "approve" and (
            ticket.assigned_site_engineer_id == current_user.id
            or submitted_version.created_by == current_user.id
        ):
            raise HTTPException(
                status_code=403,
                detail="You cannot approve a report you prepared or submitted.",
            )

        report_hash = self._submitted_report_hash(submitted_version.report_details)

        # ── ST-035 / CONF-06: evaluate configurable approval-workflow rules ──
        # The role named on each matching rule is the only one that may approve.
        # Reject stays open so a reviewer can always send the report back.
        if action == "approve":
            # Revalidate approved recommendation versions immediately before
            # approval; an entry can be deactivated or revised after submission.
            self._assert_recommendations_ready_for_submission(
                inspection,
                inspection.report_details or {},
            )
            from app.modules.approval_workflow.service import ApprovalWorkflowService
            violations = ApprovalWorkflowService(self.db).evaluate_rules_for_inspection(
                inspection=inspection,
                reviewer=current_user,
            )
            if violations:
                rule_names = "; ".join(v.rule_name for v in violations)
                required_roles = " or ".join(
                    dict.fromkeys(
                        v.required_role_name or str(v.required_role_id)
                        for v in violations
                    )
                )
                raise HTTPException(
                    status_code=403,
                    detail=(
                        f"You cannot approve this report. "
                        f"A {required_roles} must approve it. {rule_names}."
                    ),
                )

        now = utc_now()
        reviewer_name = self._resolve_name(current_user.id) or str(current_user.id)

        # REPT-07: capture state before the review for ticket history + audit.
        previous_inspection_audit = self._review_audit_snapshot(inspection)
        review_ticket = self.db.get(Ticket, inspection.ticket_id)
        previous_ticket_status = review_ticket.status if review_ticket else None
        previous_ticket_audit = self._ticket_audit_json(review_ticket)

        existing = inspection.report_details or {}

        if action == "approve":
            inspection.status = "APPROVED"
            new_fields = {
                "approved_by": reviewer_name,
                "approved_by_user_id": str(current_user.id),
                "approver_profile": reviewer_profile,
                "approved_at": now.isoformat(),
                "report_hash": report_hash,
                "remarks":     remarks or "",
                "approver_signature": self._normalize_signature(signature, reviewer_name, inspection.id),
            }
            ticket_status = self._TICKET_STATUS_APPROVED

        else:
            # Option A — return to draft (engineer edits in place)
            if rejection_type == "draft":
                inspection.status = "DRAFT"
                ticket_status     = self._TICKET_STATUS_REJECTED_DRAFT
            # Option B — return to scheduled (engineer recaptures images)
            # Option B — back to New. The ticket is assigned and visited
            # again through the normal ticket flow.
            else:
                inspection.status = "PENDING"
                ticket_status     = self._TICKET_STATUS_REJECTED_RECAPTURE

            new_fields = {
                "rejected_by":       reviewer_name,
                "rejected_by_user_id": str(current_user.id),
                "rejected_by_profile": reviewer_profile,
                "rejected_at":       now.isoformat(),
                "rejection_remarks": remarks.strip(),
                "rejection_type":    rejection_type,   # "draft" | "recapture"
                "report_hash":       report_hash,
            }

        cleaned_section_comments: list[dict] = []
        allowed_sections = {
            "executive_summary",
            "methodology",
            "findings",
            "recommendations",
        }
        for item in section_comments or []:
            section = str(item.get("section") or "").strip().lower()
            comment = str(item.get("comment") or "").strip()
            if not comment:
                continue
            if section not in allowed_sections:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unsupported report comment section: {section or '(empty)' }.",
                )
            cleaned_section_comments.append({
                "id": str(generate_uuid()),
                "section": section,
                "comment": comment,
                "resolved": False,
                "resolved_at": None,
                "resolved_by": None,
                "created_at": now.isoformat(),
                "created_by": str(current_user.id),
            })

        if cleaned_section_comments:
            existing_comments = list(existing.get("admin_section_comments") or [])
            new_fields["admin_section_comments"] = existing_comments + cleaned_section_comments

        inspection.report_details = {**existing, **new_fields}
        inspection.updated_at = now
        self.repository.update(inspection)

        submitted_version.version_status = "APPROVED" if action == "approve" else "REJECTED"
        submitted_version.reviewed_by = current_user.id
        submitted_version.reviewed_at = now
        submitted_version.review_remarks = (remarks or "").strip() or None

        if action == "reject" and rejection_type == "recapture":
            kept_rejection = {
                "rejected_by": reviewer_name,
                "rejected_by_user_id": str(current_user.id),
                "rejected_by_profile": reviewer_profile,
                "rejected_at": now.isoformat(),
                "rejection_remarks": remarks.strip(),
                "rejection_type": "recapture",
                "report_hash": report_hash,
            }
            if cleaned_section_comments:
                kept_rejection["admin_section_comments"] = (
                    list(existing.get("admin_section_comments") or [])
                    + cleaned_section_comments
                )
            inspection.report_details = kept_rejection
            inspection.status = "PENDING"
            self._clear_inspection_images(inspection.id, now)

        self._sync_ticket_from_inspections(inspection.ticket_id)
        self._record_review_trail(
            inspection=inspection,
            ticket=review_ticket,
            previous_ticket_status=previous_ticket_status,
            previous_ticket_audit=previous_ticket_audit,
            previous_inspection_audit=previous_inspection_audit,
            action=action,
            rejection_type=rejection_type,
            remarks=remarks,
            current_user=current_user,
            now=now,
        )
        self._notify_engineer_of_review_decision(
            inspection=inspection,
            submitted_version=submitted_version,
            ticket=review_ticket,
            current_user=current_user,
            action=action,
            remarks=remarks,
            rejection_type=rejection_type,
        )
        self.db.commit()
        return self._to_response(inspection, include_images=True)

    def _clear_inspection_images(self, inspection_id: UUID, now) -> None:
        """Hide images from the rejected capture so the next visit starts empty."""
        for image in self.repository.get_images_for_inspection(inspection_id):
            image.is_deleted = True
            image.deleted_at = now

    def _reset_ticket_for_recapture_reassignment(self, ticket: Ticket | None, now) -> None:
        """Return a recapture rejection to NEW so it follows the normal ticket flow."""
        if ticket is None:
            return

        schedule = TicketRepository.get_schedule_by_ticket_id(self.db, ticket.id)
        if schedule is not None and not schedule.is_deleted:
            schedule.is_deleted = True
            schedule.deleted_at = now
            schedule.updated_at = now
            TicketRepository.update_schedule(db=self.db, schedule=schedule)

        ticket.assigned_site_engineer_id = None
        ticket.accepted_at = None
        ticket.site_visited_at = None
        ticket.report_delivered_at = None
        ticket.status = "NEW"
        ticket.updated_at = now
        TicketRepository.update(db=self.db, ticket=ticket)

    def resolve_admin_section_comment(
        self,
        inspection_id: UUID,
        comment_id: str,
        current_user: User,
    ) -> InspectionResponse:
        """Mark one Admin inline report comment as resolved by the engineer."""
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        report_details = dict(inspection.report_details or {})
        comments = list(report_details.get("admin_section_comments") or [])
        target = next(
            (item for item in comments if str(item.get("id")) == str(comment_id)),
            None,
        )
        if target is None:
            raise HTTPException(status_code=404, detail="Admin section comment not found.")

        if not target.get("resolved") and not target.get("resolved_at"):
            now = utc_now()
            target["resolved"] = True
            target["resolved_at"] = now.isoformat()
            target["resolved_by"] = str(current_user.id)
            report_details["admin_section_comments"] = comments
            inspection.report_details = report_details
            inspection.updated_at = now
            self.repository.update(inspection)
            self.db.commit()
            self.db.refresh(inspection)

        return self._to_response(inspection, include_images=True)

    # ── Review history + audit trail (REPT-07) ───────────────────────────────

    @staticmethod
    def _review_audit_snapshot(inspection: Inspection) -> dict:
        """Compact audit view of a review (leaves out the large AI report JSON)."""
        rd = inspection.report_details or {}
        return {
            "id": str(inspection.id),
            "inspection_number": inspection.inspection_number,
            "ticket_id": str(inspection.ticket_id),
            "status": inspection.status,
            "approved_by": rd.get("approved_by"),
            "approver_profile": rd.get("approver_profile"),
            "approved_at": rd.get("approved_at"),
            "report_hash": rd.get("report_hash"),
            "remarks": rd.get("remarks"),
            "rejected_by": rd.get("rejected_by"),
            "rejected_by_profile": rd.get("rejected_by_profile"),
            "rejected_at": rd.get("rejected_at"),
            "rejection_remarks": rd.get("rejection_remarks"),
            "rejection_type": rd.get("rejection_type"),
        }

    @staticmethod
    def _ticket_audit_json(ticket) -> str | None:
        if ticket is None:
            return None
        import json
        from app.modules.audit_logs.utils import model_to_audit_dict
        return json.dumps(model_to_audit_dict(ticket), default=str)

    def _record_review_trail(
        self,
        *,
        inspection: Inspection,
        ticket,
        previous_ticket_status: str | None,
        previous_ticket_audit: str | None,
        previous_inspection_audit: dict,
        action: str,
        rejection_type: str | None,
        remarks: str | None,
        current_user: User,
        now,
    ) -> None:
        """
        Writes ticket_status_history and application_logs for an admin review.

        - approve: <previous> -> APPROVED (only if the ticket status changed)
        - reject:  <previous> -> REJECTED -> REPORT_DRAFTED | SITE_VISIT_SCHEDULED

        The ticket's final status is still set by _sync_ticket_status
        (unchanged behaviour). This runs inside a SAVEPOINT and never raises,
        so a history/audit problem can never block or undo the review itself.
        """
        import json
        import logging
        from datetime import timedelta

        from sqlalchemy import func, select

        from app.modules.audit_logs.enums import OperationType
        from app.modules.audit_logs.service import ApplicationLogService
        from app.modules.audit_logs.utils import calculate_changes
        from app.modules.configuration.models import TicketStatus
        from app.modules.tickets.models import TicketHistory

        # Same logger as the rest of the app, so errors reach logs/app.log.
        log = logging.getLogger("thermalai")

        # ticket_status_history stores the actor's local time, like every other
        # ticket transition (TicketService uses now_in_timezone); the lifecycle
        # tab and SLA hold calculations both rely on that convention.
        from app.common.utils import now_in_timezone
        history_now = now_in_timezone(getattr(current_user, "timezone", None))

        def status_id(name: str | None):
            if not name:
                return None
            normalised = name.strip().upper().replace(" ", "_")
            return self.db.scalar(
                select(TicketStatus.id)
                .where(
                    func.upper(func.replace(TicketStatus.name, " ", "_"))
                    == normalised
                )
                .limit(1)
            )

        try:
            with self.db.begin_nested():
                # ── ticket_status_history ────────────────────────────────
                steps: list[tuple[str, str, str | None]] = []
                new_ticket_status = ticket.status if ticket is not None else None

                if ticket is not None and previous_ticket_status:
                    if action == "approve":
                        if previous_ticket_status != new_ticket_status:
                            steps.append((
                                previous_ticket_status,
                                new_ticket_status,
                                (remarks or "").strip() or None,
                            ))
                    else:
                        if previous_ticket_status != "REJECTED":
                            steps.append((
                                previous_ticket_status,
                                "REJECTED",
                                f"Report rejected: {(remarks or '').strip()}",
                            ))
                        steps.append((
                            "REJECTED",
                            new_ticket_status,
                            "Returned for a new image and analysis. Ticket stays in Ready for Inspection."
                            if rejection_type == "recapture"
                            else "Returned to draft. Update Findings and QC only.",
                        ))

                for offset, (from_name, to_name, reason) in enumerate(steps):
                    to_id = status_id(to_name)
                    if to_id is None:
                        log.warning(
                            "Review history skipped: ticket status '%s' not configured "
                            "| ticket_id=%s", to_name, ticket.id,
                        )
                        continue
                    self.db.add(TicketHistory(
                        id=generate_uuid(),
                        ticket_id=ticket.id,
                        from_status_id=status_id(from_name),
                        to_status_id=to_id,
                        changed_by=current_user.id,
                        # +1s per step keeps the 2-step reject in order in the
                        # lifecycle tab (history is ordered by changed_at).
                        changed_at=history_now + timedelta(seconds=offset),
                        reason=reason,
                    ))
                self.db.flush()

                # ── application_logs ─────────────────────────────────────
                audit = ApplicationLogService(self.db)

                previous_value = json.dumps(previous_inspection_audit, default=str)
                latest_value = json.dumps(
                    self._review_audit_snapshot(inspection), default=str
                )
                verb = "approved" if action == "approve" else f"rejected ({rejection_type})"
                audit.save_log(
                    message=f"Inspection {inspection.inspection_number} report {verb}",
                    user_name=current_user.email,
                    operation=OperationType.UPDATE,
                    module="INSPECTION_MANAGEMENT",
                    entity_type="INSPECTION",
                    entity_id=inspection.id,
                    previous_value=previous_value,
                    latest_value=latest_value,
                    changes=calculate_changes(previous_value, latest_value),
                )

                if (
                    ticket is not None
                    and previous_ticket_audit is not None
                    and previous_ticket_status != new_ticket_status
                ):
                    ticket_latest = self._ticket_audit_json(ticket)
                    audit.save_log(
                        message=(
                            f"Ticket {ticket.ticket_number} status updated from "
                            f"{previous_ticket_status} to {new_ticket_status} "
                            f"(action: INSPECTION_{action.upper()})"
                        ),
                        user_name=current_user.email,
                        operation=OperationType.UPDATE,
                        module="TICKET_MANAGEMENT",
                        entity_type="TICKET",
                        entity_id=ticket.id,
                        previous_value=previous_ticket_audit,
                        latest_value=ticket_latest,
                        changes=calculate_changes(previous_ticket_audit, ticket_latest),
                    )
        except Exception:
            log.exception(
                "Failed to record review history/audit | inspection_id=%s",
                inspection.id,
            )

    # ── Generate PDF report ───────────────────────────────────────────────────

    def generate_pdf_report(
        self,
        inspection_id: UUID,
        *,
        allow_preview: bool = False,
        report_details_override: dict | None = None,
        release_checksum: str | None = None,
        generated_at: datetime | None = None,
        timezone_name: str | None = None,
    ) -> bytes:
        """
        Generates a PDF report using the selected template and saved AI analysis.

        Normal downloads require APPROVED status. Preview requests may render
        reports before approval, but only when saved report details are present.

        Uses only the standard library + reportlab (already in requirements
        because many Python data projects ship it).  Falls back to a plain
        text-based PDF if the richer layout fails.

        Returns raw PDF bytes — caller sends as StreamingResponse.
        """
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        if not allow_preview and inspection.status != "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="Only APPROVED inspection reports can be downloaded.",
            )

        # rd = inspection.report_details or {}
        rd = (
            report_details_override
            if report_details_override is not None
            else (inspection.report_details or {})
        )
        if isinstance(rd, dict) and rd.get("findings_review"):
            rd = self._apply_reviewed_classification(rd)
            rd = self._with_optional_normal_guidance(inspection, rd)
        if allow_preview and not rd:
            raise HTTPException(
                status_code=409,
                detail="This inspection has no saved AI analysis/report details to preview.",
            )
        template = (
            self.db.get(ReportTemplate, inspection.report_template_id)
            if inspection.report_template_id
            else None
        )
        if inspection.report_template_id and (
            not template or template.is_deleted or not template.is_active
        ):
            raise HTTPException(
                status_code=409,
                detail="The selected report template is no longer active.",
            )

        if isinstance(rd, dict) and isinstance(rd.get("joint_analysis"), dict):
            from app.modules.inspections.joint_report_pdf import build_joint_report_pdf

            joint_auto_sections = ReportAutoSections.model_validate(
                assemble_report_auto_sections(self.db, inspection, rd)
            ).model_dump()
            return build_joint_report_pdf(
                inspection=inspection,
                rd=rd,
                generated_at=self._report_time(inspection, generated_at, timezone_name),
                template=template,
                release_checksum=release_checksum,
                auto_sections=joint_auto_sections,
            )

        try:
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.units import cm
            from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
            from reportlab.lib import colors
            from reportlab.platypus import (
                SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
                HRFlowable, KeepTogether, PageBreak,
            )
            import io as _io

            buf = _io.BytesIO()
            # topMargin must be >= header bar height (1.6 cm) + gap so content never slides under bar
            doc = SimpleDocTemplate(
                buf,
                pagesize=A4,
                leftMargin=2 * cm,
                rightMargin=2 * cm,
                topMargin=2.8 * cm,
                bottomMargin=2.8 * cm,
            )
            if release_checksum:
                # Keep the checksum field as literal ASCII so it can be sealed.
                doc.pageCompression = 0
            styles = getSampleStyleSheet()
            primary_hex   = (getattr(template, "primary_color",   None) if template else None) or "#0d9488"
            secondary_hex = (getattr(template, "secondary_color", None) if template else None) or "#0f172a"
            try:
                primary_color   = colors.HexColor(primary_hex)
                secondary_color = colors.HexColor(secondary_hex)
            except Exception:
                primary_color   = colors.HexColor("#0d9488")
                secondary_color = colors.HexColor("#0f172a")

            _body_fs  = (getattr(template, "body_font_size",   None) if template else None) or 9
            _title_fs = (getattr(template, "title_font_size",  None) if template else None) or 18
            _h2_fs    = (getattr(template, "header_font_size", None) if template else None) or 11

            title_style = ParagraphStyle(
                "ReportTitle",
                parent=styles["Title"],
                fontSize=_title_fs,
                textColor=secondary_color,
                spaceAfter=4,
                leading=_title_fs * 1.2,
            )
            h2_style = ParagraphStyle(
                "H2",
                parent=styles["Heading2"],
                fontSize=_h2_fs,
                textColor=primary_color,
                spaceBefore=12,
                spaceAfter=4,
                keepWithNext=1,          # heading NEVER orphaned at bottom of page
                leading=_h2_fs * 1.3,
                borderPad=0,
                borderWidth=0,
            )
            body_style = ParagraphStyle(
                "Body",
                parent=styles["BodyText"],
                fontSize=_body_fs,
                leading=_body_fs * 1.55,
                spaceAfter=2,
            )
            muted_style = ParagraphStyle(
                "Muted",
                parent=body_style,
                fontSize=max(7, _body_fs - 1),
                textColor=colors.HexColor("#64748b"),
                fontName="Helvetica-Oblique",
            )

            # ── Load logo bytes once (shared by draw_page) ──────────────────
            _logo_image_buf: "_io.BytesIO | None" = None
            _logo_w = (getattr(template, "logo_width",  None) if template else None) or 80
            _logo_h = (getattr(template, "logo_height", None) if template else None) or 28
            logo_url = (getattr(template, "logo_url", None) if template else None) or ""
            if logo_url:
                try:
                    from app.core.minio_client import minio_client, MINIO_BUCKET
                    _url_path = logo_url.replace("https://", "").replace("http://", "")
                    _url_path = "/" + "/".join(_url_path.split("/")[1:])
                    _bucket_prefix = f"/{MINIO_BUCKET}/"
                    if _url_path.startswith(_bucket_prefix):
                        _obj_name = _url_path[len(_bucket_prefix):]
                        _logo_buf = _io.BytesIO()
                        _resp = minio_client.get_object(MINIO_BUCKET, _obj_name)
                        try:
                            _logo_buf.write(_resp.read())
                        finally:
                            _resp.close()
                            _resp.release_conn()
                        _logo_buf.seek(0)
                        _logo_image_buf = _logo_buf
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning(
                        "generate_pdf_report: could not load logo from '%s'", logo_url
                    )

            def draw_page(canvas, document):
                canvas.saveState()
                page_width, page_height = A4

                # ── Full-width colored header bar (matches template preview) ─
                bar_h = 1.6 * cm
                bar_y = page_height - bar_h
                canvas.setFillColor(primary_color)
                canvas.rect(0, bar_y, page_width, bar_h, fill=1, stroke=0)

                # Accent line below header bar (secondary colour, 3pt)
                canvas.setStrokeColor(secondary_color)
                canvas.setLineWidth(3)
                canvas.line(0, bar_y, page_width, bar_y)

                # Logo inside header bar (left-aligned, vertically centred)
                _header_x = 2 * cm
                if _logo_image_buf is not None:
                    try:
                        from reportlab.lib.utils import ImageReader as _IR
                        _logo_image_buf.seek(0)
                        _ir = _IR(_logo_image_buf)
                        _iw, _ih = _ir.getSize()
                        _max_logo_w = _logo_w * 0.75
                        _max_logo_h = _logo_h * 0.75
                        _scale = min(_max_logo_w / _iw, _max_logo_h / _ih, 1.0)
                        _draw_w = _iw * _scale
                        _draw_h = _ih * _scale
                        _logo_y = bar_y + (bar_h - _draw_h) / 2
                        _logo_image_buf.seek(0)
                        canvas.drawImage(
                            _IR(_logo_image_buf),
                            2 * cm, _logo_y,
                            width=_draw_w, height=_draw_h,
                            preserveAspectRatio=True, mask="auto",
                        )
                        _header_x = 2 * cm + _draw_w + 8
                    except Exception:
                        _header_x = 2 * cm

                # Header text (right side of bar, white, right-aligned)
                header = (getattr(template, "header_text", None) if template else None) or "ThermalAI | Inspection Report"
                canvas.setFillColor(colors.white)
                canvas.setFont("Helvetica-Bold", (getattr(template, "header_font_size", None) if template else None) or 10)
                _text_y = bar_y + (bar_h - ((getattr(template, "header_font_size", None) if template else None) or 10)) / 2
                canvas.drawRightString(page_width - 2 * cm, _text_y, str(header)[:150])

                # ── Footer ────────────────────────────────────────────────────
                canvas.setStrokeColor(primary_color)
                canvas.setLineWidth(0.8)
                canvas.line(2 * cm, 1.8 * cm, page_width - 2 * cm, 1.8 * cm)
                footer = (getattr(template, "footer_text", None) if template else None) or "Generated by ThermalAI"
                canvas.setFillColor(colors.HexColor("#64748b"))
                canvas.setFont("Helvetica", (getattr(template, "footer_font_size", None) if template else None) or 8)
                canvas.drawString(2 * cm, 1.25 * cm, str(footer)[:150])
                canvas.drawRightString(page_width - 2 * cm, 1.25 * cm, f"Page {document.page}")

                canvas.restoreState()

            # ── Shared helper: two-column key/value table ────────────────────
            def _kv_table(rows: list[list[str]]) -> "Table":
                t = Table(rows, colWidths=[5 * cm, 12 * cm])
                t.setStyle(TableStyle([
                    ("BACKGROUND",     (0, 0), (-1, 0),  primary_color),
                    ("TEXTCOLOR",      (0, 0), (-1, 0),  colors.white),
                    ("FONTNAME",       (0, 0), (-1, 0),  "Helvetica-Bold"),
                    ("FONTSIZE",       (0, 0), (-1, -1), _body_fs),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f9")]),
                    ("GRID",           (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                    ("LEFTPADDING",    (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING",   (0, 0), (-1, -1), 6),
                    ("TOPPADDING",     (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING",  (0, 0), (-1, -1), 4),
                    ("VALIGN",         (0, 0), (-1, -1), "TOP"),
                    ("WORDWRAP",       (0, 0), (-1, -1), "CJK"),
                ]))
                return t

            # ── Shared helper: section block kept together ───────────────────
            def _section(heading: str, *flowables) -> "KeepTogether":
                """Wrap a heading + its immediate content so they never split across pages."""
                items = [Paragraph(heading, h2_style)]
                items.extend(flowables)
                return KeepTogether(items)

            # ── Shared helper: render base64 image into story ────────────────
            def _append_b64_image(
                story_list: list,
                b64_str: str,
                caption: str,
                max_w: float = 8 * cm,
                max_h: float = 6 * cm,
            ) -> None:
                """Decode a base64 PNG/JPEG and append as an Image flowable."""
                try:
                    import base64 as _b64
                    from reportlab.platypus import Image as RLImage
                    raw = _b64.b64decode(b64_str)
                    img_buf = _io.BytesIO(raw)
                    from reportlab.lib.utils import ImageReader as _IR2
                    ir = _IR2(img_buf)
                    iw, ih = ir.getSize()
                    scale = min(max_w / iw, max_h / ih, 1.0)
                    img_buf.seek(0)
                    story_list.append(RLImage(img_buf, width=iw * scale, height=ih * scale))
                    if caption:
                        story_list.append(Paragraph(
                            caption,
                            ParagraphStyle(
                                "ImgCaption", parent=body_style,
                                fontSize=8, textColor=colors.HexColor("#64748b"),
                                spaceBefore=2, spaceAfter=6,
                            ),
                        ))
                except Exception:
                    pass  # silently skip if image cannot be decoded

            def _append_stored_image(
                story_list: list,
                storage_url: str,
                caption: str,
                max_w: float = 5 * cm,
                max_h: float = 3.5 * cm,
            ) -> None:
                """Load an extra finding photo from object storage into the PDF."""
                try:
                    from reportlab.platypus import Image as RLImage
                    from reportlab.lib.utils import ImageReader as _IR2
                    from app.core.minio_client import download_file

                    object_name = self._object_name_from_storage_url(storage_url)
                    if not object_name:
                        return
                    img_buf = _io.BytesIO(download_file(object_name))
                    ir = _IR2(img_buf)
                    iw, ih = ir.getSize()
                    scale = min(max_w / iw, max_h / ih, 1.0)
                    img_buf.seek(0)
                    story_list.append(RLImage(img_buf, width=iw * scale, height=ih * scale))
                    if caption:
                        story_list.append(Paragraph(
                            caption,
                            ParagraphStyle(
                                "ImgCaption", parent=body_style,
                                fontSize=8, textColor=colors.HexColor("#64748b"),
                                spaceBefore=2, spaceAfter=6,
                            ),
                        ))
                except Exception:
                    pass

            story = []

            # ══════════════════════════════════════════════════════════════════
            # SECTION 11 STRUCTURE  (ST-114 / REPT-01)
            # Cover · 1 Exec Summary · 2 Methodology · 3 Competence ·
            # 4 Findings · 5 Risk Summary · 6 Recommendations ·
            # 7 Exclusions · 8 Sign-Off · 9 Standard Clauses · 10 Disclaimer
            # ══════════════════════════════════════════════════════════════════

            report_title = (getattr(template, "name", None) if template else None) or "Inspection Report"
            auto_sections = ReportAutoSections.model_validate(
                assemble_report_auto_sections(
                    self.db,
                    inspection,
                    rd if isinstance(rd, dict) else None,
                )
            ).model_dump()
            status_label = inspection.status.replace("_", " ").title()
            panels_detected = rd.get("panels_detected", 0) or 0
            cls_top         = (rd.get("image_classification") or {}).get("defect_class", "")
            narrative_html  = rd.get("narrative_html", "") or rd.get("narrative_observations", "")
            engineer_rec    = rd.get("recommendation", "")
            panels          = rd.get("panels", [])
            recommendation_library_enforced = bool(
                rd.get("recommendation_library_enforced")
            )
            findings_review_by_panel = {
                int(item["panel_index"]): item
                for item in (rd.get("findings_review") or [])
                if isinstance(item, dict) and item.get("panel_index") is not None
            }

            # Resolve the engineer-effective classification and severity for
            # each panel so report labels/priorities follow application mappings
            # and manual overrides instead of legacy global labels.
            report_findings_by_panel: dict[int, dict] = {}
            if recommendation_library_enforced:
                try:
                    report_asset_name, _ = self._asset_name_code(inspection.asset_id)
                    report_findings_by_panel = {
                        int(row["panel_index"]): row
                        for row in self._derive_findings(
                            rd,
                            application_type=inspection.application_type,
                            customer_id=self._inspection_customer_id(inspection),
                            asset_name=report_asset_name,
                        )
                        if row.get("panel_index") is not None
                    }
                except Exception:
                    logger.exception(
                        "Could not resolve application-specific findings for report %s",
                        inspection.id,
                    )

            report_severity_rank = {
                "critical": 1,
                "high": 2,
                "major": 2,
                "medium": 3,
                "minor": 3,
                "low": 4,
                "advisory": 4,
            }

            def _report_panel_classification(panel: dict) -> tuple[int, str, str]:
                panel_index = int(panel.get("panel_index", 0) or 0)
                review = findings_review_by_panel.get(panel_index, {})
                mapped = report_findings_by_panel.get(panel_index, {})
                raw_key = (
                    review.get("override_defect_class")
                    or mapped.get("effective_failure_mode")
                    or panel.get("defect_class")
                    or ""
                )
                effective_key = str(raw_key).strip().lower()
                failure_label = (
                    mapped.get("effective_failure_label")
                    or (effective_key.replace("_", " ").title() if effective_key else "Unknown")
                )
                selection = review.get("recommendation_selection") or {}
                severity = (
                    review.get("override_severity")
                    or mapped.get("effective_severity")
                    or selection.get("severity")
                    or mapped.get("severity")
                    or self._SEVERITY_RANK.get(effective_key, (99, "Unknown", "#6b7280"))[1]
                )
                rank = report_severity_rank.get(str(severity).strip().lower(), 99)
                return rank, failure_label, str(severity)

            # ── Optical fallback: use image_classification as Panel 1 ────────
            # For optical images panels is always [] but image_classification
            # has the defect_class and confidence from DenseNet121.
            # Synthesise a single panel entry so sections 5 & 6 are populated.
            if not panels and cls_top:
                img_cls = rd.get("image_classification") or {}
                panels = [
                    {
                        "panel_index": 0,
                        "defect_class": cls_top,
                        "confidence":   img_cls.get("confidence"),
                        "min_temp":     None,
                        "avg_temp":     None,
                        "max_temp":     None,
                        "efficiency":   None,
                    }
                ]

            # ── COVER PAGE ───────────────────────────────────────────────────
            cover_title_style = ParagraphStyle(
                "CoverTitle", parent=styles["Title"],
                fontSize=28, textColor=primary_color,
                alignment=1, spaceAfter=10, leading=36,
            )
            cover_sub_style = ParagraphStyle(
                "CoverSub", parent=body_style,
                fontSize=13, textColor=secondary_color,
                alignment=1, spaceAfter=6,
            )
            cover_meta_style = ParagraphStyle(
                "CoverMeta", parent=body_style,
                fontSize=10, textColor=colors.HexColor("#64748b"),
                alignment=1, spaceAfter=4,
            )
            story.append(Spacer(1, 2 * cm))
            story.append(Paragraph(str(report_title), cover_title_style))
            story.append(HRFlowable(width="60%", thickness=3, color=primary_color, hAlign="CENTER", spaceAfter=10))
            story.append(Paragraph(f"{inspection.application_type} — Thermal Inspection", cover_sub_style))
            story.append(Spacer(1, 0.3 * cm))
            cover_meta = [
                ["Inspection No",   inspection.inspection_number],
                ["Status",          status_label],
                ["Manufacturer",    str(rd.get("manufacturer", "—"))],
                ["Panel Age",       f"{rd.get('panel_age', '—')} yrs"],
                ["Panels Detected", str(panels_detected or "—")],
                ["Analysed At",     str(rd.get("analyzed_at", "—"))[:19].replace("T", " ")],
                ["Standard",        standards_cover_label(auto_sections)],
            ]
            cover_t = Table(cover_meta, colWidths=[5 * cm, 10 * cm], hAlign="CENTER")
            cover_t.setStyle(TableStyle([
                ("FONTSIZE",       (0, 0), (-1, -1), _body_fs),
                ("FONTNAME",       (0, 0), (0, -1),  "Helvetica-Bold"),
                ("TEXTCOLOR",      (0, 0), (0, -1),  secondary_color),
                ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("GRID",           (0, 0), (-1, -1), 0.3, colors.HexColor("#e2e8f0")),
                ("LEFTPADDING",    (0, 0), (-1, -1), 8),
                ("TOPPADDING",     (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING",  (0, 0), (-1, -1), 5),
                ("ALIGN",          (0, 0), (-1, -1), "LEFT"),
            ]))
            story.append(cover_t)
            story.append(Spacer(1, 1.5 * cm))
            story.append(Paragraph(
                f"<i>Generated on {self._report_time(inspection, generated_at, timezone_name):%d %B %Y at %H:%M %Z}</i>",
                cover_meta_style,
            ))
            story.append(Spacer(1, 0.6 * cm))

            # ── SECTION 1 — EXECUTIVE SUMMARY ───────────────────────────────
            exec_items = [Paragraph("1. Executive Summary", h2_style)]
            exec_items.append(Paragraph(
                f"This report presents the findings of a thermal inspection conducted "
                f"on asset <b>{inspection.application_type}</b> "
                f"(Inspection No: <b>{inspection.inspection_number}</b>).",
                body_style,
            ))
            if panels_detected:
                exec_items.append(Paragraph(
                    f"<b>{panels_detected}</b> solar panel(s) were individually detected and analysed.",
                    body_style,
                ))
            if cls_top:
                exec_items.append(Paragraph(
                    f"Overall AI classification: <b>{cls_top.replace('_', ' ').title()}</b>.",
                    body_style,
                ))
            # ST-117: safety note shown with every recommendation.
            safety_note_style = ParagraphStyle(
                "SafetyNote",
                parent=body_style,
                fontSize=max(7, _body_fs - 1),
                leading=max(7, _body_fs - 1) * 1.4,
                textColor=colors.HexColor("#92400e"),
                backColor=colors.HexColor("#fffbeb"),
                borderColor=colors.HexColor("#f59e0b"),
                borderWidth=0.6,
                borderPadding=5,
                spaceBefore=6,
                spaceAfter=6,
            )
            safety_note = Paragraph(
                f"<b>Safety notice:</b> {RECOMMENDATION_SAFETY_NOTE}",
                safety_note_style,
            )

            if engineer_rec:
                exec_items.append(Paragraph(f"<b>Recommended action:</b> {engineer_rec}", body_style))
                exec_items.append(safety_note)
            story.append(KeepTogether(exec_items))

            # ── SECTION 2 — METHODOLOGY & EQUIPMENT ─────────────────────────
            image_type_label = "FLIR Thermal Imaging" if rd.get("image_type") == "flir" else "Optical Imaging"
            methodology_table = [
                ["Field",              "Detail"],
                ["Inspection Method",  image_type_label],
                ["Image Type",         str(rd.get("image_type", "—")).upper()],
                ["Manufacturer",       str(rd.get("manufacturer", "—"))],
                ["Panel Age",          f"{rd.get('panel_age', '—')} yrs"],
            ]
            for row in auto_sections.get("methodology_rows") or []:
                methodology_table.append([
                    Paragraph(xml_text(row.get("label", "")), body_style),
                    Paragraph(xml_text(row.get("value", "")), body_style),
                ])
            story.append(KeepTogether([
                Paragraph("2. Methodology &amp; Equipment", h2_style),
                _kv_table(methodology_table),
            ]))

            def _template_items(value):
                if not value:
                    return []
                if isinstance(value, str):
                    return [value]
                if isinstance(value, dict):
                    value = list(value.values())
                items = []
                for item in value:
                    if isinstance(item, str):
                        items.append(item)
                    elif isinstance(item, dict):
                        title = item.get("title") or item.get("name", "")
                        content = item.get("content") or item.get("description") or item.get("text", "")
                        text = ": ".join(str(x) for x in (title, content) if x)
                        if text:
                            items.append(text)
                    else:
                        items.append(str(item))
                return items

            limit_heading = ParagraphStyle(
                "LimitHeading",
                parent=body_style,
                fontName="Helvetica-Bold",
                fontSize=_body_fs + 1,
                textColor=secondary_color,
                spaceBefore=8,
                spaceAfter=3,
            )
            if template:
                clauses = _template_items(template.standard_clauses)
                if clauses:
                    limit_block = [Paragraph("Inspection limits", limit_heading)]
                    for clause in clauses:
                        limit_block.append(Paragraph(f"• {xml_text(clause)}", body_style))
                    story.append(KeepTogether(limit_block))
                if template.disclaimer:
                    story.append(KeepTogether([
                        Paragraph("Disclaimer", limit_heading),
                        Paragraph(xml_text(template.disclaimer), muted_style),
                    ]))

            # ── SECTION 3 — COMPETENCE DECLARATION ──────────────────────────
            competence_table = [["Field", "Detail"]]
            for row in auto_sections.get("competence_rows") or []:
                competence_table.append([
                    Paragraph(xml_text(row.get("label", "")), body_style),
                    Paragraph(xml_text(row.get("value", "")), body_style),
                ])
            story.append(KeepTogether([
                Paragraph("3. Competence Declaration", h2_style),
                _kv_table(competence_table),
            ]))

            # ── SECTION 4 — FINDINGS (per-asset detail) ──────────────────────
            if panels:
                # Summary table
                panel_data = [["Panel", "Defect", "Conf.", "Min/Avg/Max °C", "Eff. %", "Remaining"]]
                for p in panels:
                    mn  = p.get("min_temp") or "—"
                    avg = p.get("avg_temp") or "—"
                    mx  = p.get("max_temp") or "—"
                    _, effective_defect_label, _ = _report_panel_classification(p)
                    panel_data.append([
                        str((p.get("panel_index") or 0) + 1),
                        effective_defect_label,
                        f"{(p.get('confidence') or 0) * 100:.0f}%",
                        f"{mn} / {avg} / {mx}",
                        str(p.get("efficiency") or "—"),
                        f"{p.get('years_remaining') or '—'} yrs",
                    ])
                pt = Table(
                    panel_data,
                    colWidths=[1.2*cm, 3.5*cm, 1.6*cm, 5.5*cm, 2.0*cm, 3.2*cm],
                    repeatRows=1,
                )
                pt.setStyle(TableStyle([
                    ("BACKGROUND",     (0, 0), (-1, 0), colors.HexColor("#7c3aed")),
                    ("TEXTCOLOR",      (0, 0), (-1, 0), colors.white),
                    ("FONTNAME",       (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE",       (0, 0), (-1, -1), _body_fs),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f3ff")]),
                    ("GRID",           (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                    ("LEFTPADDING",    (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING",   (0, 0), (-1, -1), 4),
                    ("TOPPADDING",     (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING",  (0, 0), (-1, -1), 3),
                    ("ALIGN",          (0, 0), (-1, 0),  "CENTER"),
                    ("ALIGN",          (0, 1), (0, -1),  "CENTER"),
                    ("ALIGN",          (1, 1), (1, -1),  "LEFT"),
                    ("ALIGN",          (2, 1), (-1, -1), "CENTER"),
                    ("VALIGN",         (0, 0), (-1, -1), "MIDDLE"),
                ]))

                section4: list = [Paragraph("4. Findings", h2_style), pt, Spacer(1, 8)]

                panel_heading_style = ParagraphStyle(
                    "PanelH", parent=body_style,
                    fontSize=_body_fs + 1, fontName="Helvetica-Bold",
                    textColor=secondary_color, spaceBefore=8, spaceAfter=3,
                )
                for p in panels:
                    panel_num = (p.get("panel_index") or 0) + 1
                    _, effective_defect_label, _ = _report_panel_classification(p)
                    defect = effective_defect_label
                    conf_pct  = (p.get("confidence") or 0) * 100
                    panel_block: list = [
                        Paragraph(f"Panel {panel_num} — {defect} ({conf_pct:.0f}% confidence)", panel_heading_style),
                    ]
                    hotspot_b64 = p.get("hotspot_image", "")
                    optical_b64 = p.get("optical_image", "")
                    img_cells: list = []
                    if hotspot_b64:
                        img_buf_h: list = []
                        _append_b64_image(img_buf_h, hotspot_b64, "Thermal Hotspot", max_w=5.5*cm, max_h=4*cm)
                        if img_buf_h: img_cells.append(img_buf_h)
                    if optical_b64:
                        img_buf_o: list = []
                        _append_b64_image(img_buf_o, optical_b64, "Optical", max_w=5.5*cm, max_h=4*cm)
                        if img_buf_o: img_cells.append(img_buf_o)
                    if len(img_cells) == 2:
                        it = Table([[img_cells[0][0], img_cells[1][0]]], colWidths=[8.5*cm, 8.5*cm])
                        it.setStyle(TableStyle([
                            ("VALIGN",  (0, 0), (-1, -1), "TOP"),
                            ("ALIGN",   (0, 0), (-1, -1), "CENTER"),
                            ("LEFTPADDING",  (0, 0), (-1, -1), 0),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ]))
                        panel_block.append(it)
                    elif len(img_cells) == 1:
                        panel_block.extend(img_cells[0])

                    # Extra engineer photos are stored as object-storage URLs.
                    fp_list = (rd.get("finding_photos") or {}).get(str(p.get("panel_index", 0)), [])
                    if isinstance(fp_list, list):
                        for fp in fp_list:
                            if not isinstance(fp, dict):
                                continue
                            fp_buf: list = []
                            _append_stored_image(
                                fp_buf,
                                fp.get("storage_url", ""),
                                fp.get("caption", ""),
                            )
                            panel_block.extend(fp_buf)

                    st = Table([
                        ["Metric", "Value", "Metric", "Value"],
                        ["Min Temp",   f"{p.get('min_temp', '—')} °C",   "Efficiency", f"{p.get('efficiency', '—')} %"],
                        ["Avg Temp",   f"{p.get('avg_temp', '—')} °C",   "Lifespan",   f"{p.get('predicted_total_lifespan', '—')} yrs"],
                        ["Max Temp",   f"{p.get('max_temp', '—')} °C",   "Remaining",  f"{p.get('years_remaining', '—')} yrs"],
                    ], colWidths=[3*cm, 4.5*cm, 3*cm, 4.5*cm])
                    st.setStyle(TableStyle([
                        ("BACKGROUND",    (0, 0), (-1, 0),  colors.HexColor("#f1f5f9")),
                        ("FONTNAME",      (0, 0), (-1, 0),  "Helvetica-Bold"),
                        ("FONTSIZE",      (0, 0), (-1, -1), _body_fs),
                        ("GRID",          (0, 0), (-1, -1), 0.3, colors.HexColor("#e2e8f0")),
                        ("LEFTPADDING",   (0, 0), (-1, -1), 5),
                        ("TOPPADDING",    (0, 0), (-1, -1), 3),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
                    ]))
                    panel_block.append(st)
                    panel_block.append(Spacer(1, 6))
                    section4.append(KeepTogether(panel_block))
                    try:
                        from reportlab.platypus import Image as RLImage
                        from reportlab.lib.utils import ImageReader as _ChartReader
                        from app.modules.inspections.report_charts import render_panel_charts

                        chart_caption = ParagraphStyle(
                            f"ChartCaption{panel_num}",
                            parent=body_style,
                            fontSize=8,
                            textColor=colors.HexColor("#64748b"),
                            spaceBefore=1,
                            spaceAfter=8,
                        )
                        for caption, png in render_panel_charts(p):
                            chart_buf = _io.BytesIO(png)
                            chart_w, chart_h = _ChartReader(chart_buf).getSize()
                            chart_buf.seek(0)
                            chart_scale = min((16 * cm) / chart_w, (11 * cm) / chart_h, 1.0)
                            section4.append(RLImage(
                                chart_buf,
                                width=chart_w * chart_scale,
                                height=chart_h * chart_scale,
                            ))
                            section4.append(Paragraph(caption, chart_caption))
                    except Exception:
                        logger.exception(
                            "Could not draw thermal charts for panel %s",
                            panel_num,
                        )

                story.extend(section4)

            # ── SECTION 5 — RISK SUMMARY (classification-based sorting) ─────────────
            if panels:
                from xml.sax.saxutils import escape as risk_escape

                sorted_panels = sorted(
                    panels,
                    key=lambda p: _report_panel_classification(p)[0],
                )

                risk_fs = min(_body_fs, 9)
                risk_cell_style = ParagraphStyle(
                    "RiskCell",
                    parent=body_style,
                    fontSize=risk_fs,
                    leading=risk_fs * 1.3,
                    spaceBefore=0,
                    spaceAfter=0,
                    splitLongWords=1,
                )
                risk_header_style = ParagraphStyle(
                    "RiskHeader",
                    parent=risk_cell_style,
                    fontName="Helvetica-Bold",
                    textColor=colors.white,
                )

                def risk_cell(value, *, header=False):
                    return Paragraph(
                        risk_escape(str(value)),
                        risk_header_style if header else risk_cell_style,
                    )

                risk_rows = [[
                    risk_cell(label, header=True)
                    for label in (
                        "Panel",
                        "Defect",
                        "Classification severity",
                        "Thermal severity",
                        "Eff. %",
                        "Max °C",
                    )
                ]]

                for p in sorted_panels:
                    _, defect_label, severity_label = (
                        _report_panel_classification(p)
                    )
                    thermal_label = thermal_severity_label(
                        p.get("thermal_classification"),
                        context=rd.get("thermal_context"),
                    )

                    risk_rows.append([
                        risk_cell((p.get("panel_index") or 0) + 1),
                        risk_cell(defect_label),
                        risk_cell(severity_label),
                        risk_cell(thermal_label),
                        risk_cell(
                            p.get("efficiency")
                            if p.get("efficiency") is not None
                            else "—"
                        ),
                        risk_cell(
                            p.get("max_temp")
                            if p.get("max_temp") is not None
                            else "—"
                        ),
                    ])

                # Default frame padding is 6 pt on each horizontal side.
                risk_width = doc.width - 12
                rt = Table(
                    risk_rows,
                    colWidths=[
                        risk_width * fraction
                        for fraction in (
                            0.08, 0.22, 0.27, 0.21, 0.11, 0.11
                        )
                    ],
                    repeatRows=1,
                    splitByRow=1,
                    hAlign="LEFT",
                )
                rt.setStyle(TableStyle([
                    (
                        "BACKGROUND",
                        (0, 0), (-1, 0),
                        primary_color,
                    ),
                    (
                        "ROWBACKGROUNDS",
                        (0, 1), (-1, -1),
                        [colors.white, colors.HexColor("#fff7ed")],
                    ),
                    (
                        "GRID",
                        (0, 0), (-1, -1),
                        0.4, colors.HexColor("#e2e8f0"),
                    ),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]))

                risk_heading_style = ParagraphStyle(
                    "RiskHeading",
                    parent=h2_style,
                    keepWithNext=True,
                )
                risk_note_style = ParagraphStyle(
                    "RiskNote",
                    parent=muted_style,
                    keepWithNext=True,
                    spaceAfter=4,
                )

                story.extend([
                    Paragraph(
                        "5. Risk Summary",
                        risk_heading_style,
                    ),
                    Paragraph(
                        "Panels are sorted by classification severity, "
                        "highest first (including reviewer overrides). "
                        "Thermal severity is shown separately and does "
                        "not affect this order.",
                        risk_note_style,
                    ),
                    rt,
                ])

            # ── SECTION 6 — RECOMMENDATIONS ──────────────────────────────────
            rec_section: list = [Paragraph("6. Recommendations", h2_style)]
            if engineer_rec:
                rec_section.append(Paragraph(
                    f"<b>Engineer recommendation:</b> {engineer_rec}", body_style,
                ))
                rec_section.append(Spacer(1, 4))

            if panels:
                from xml.sax.saxutils import escape as xml_escape

                action_rows_s6 = [["Panel", "Priority", "Approved recommendation", "Notes"]]
                for panel in sorted(
                    panels,
                    key=lambda item: _report_panel_classification(item)[0],
                ):
                    panel_index = int(panel.get("panel_index", 0) or 0)
                    review = findings_review_by_panel.get(panel_index, {})
                    mapped = report_findings_by_panel.get(panel_index, {})
                    selection = review.get("recommendation_selection") or {}
                    effective_key = str(
                        review.get("override_defect_class")
                        or mapped.get("effective_failure_mode")
                        or panel.get("defect_class")
                        or ""
                    ).strip().lower()
                    _, effective_defect_label, effective_severity_label = _report_panel_classification(panel)

                    if recommendation_library_enforced:
                        decision = review.get("review_decision")
                        if decision not in {"confirmed", "edited"}:
                            # Rejected or unreviewed findings are not issued as actions.
                            continue
                        if effective_key == "normal":
                            # Normal is not a corrective failure. Include only its
                            # optional, explicitly approved Advisory guidance.
                            action_text = (
                                review.get("engineer_recommendation_text")
                                or selection.get("resolved_text")
                            )
                            if not action_text:
                                continue
                        elif review.get("recommendation_required") is False:
                            continue
                        else:
                            action_text = (
                                review.get("engineer_recommendation_text")
                                or selection.get("resolved_text")
                                or "No approved recommendation selected."
                            )
                        priority_label = (
                            selection.get("severity")
                            or review.get("override_severity")
                            or effective_severity_label
                        )
                    else:
                        # Preserve historical output for reports created before ST-030.
                        _, _legacy_label, legacy_severity_label = _report_panel_classification(panel)
                        action_text = panel.get("recommended_action") or "Review panel condition."
                        priority_label = legacy_severity_label

                    action_rows_s6.append([
                        f"Panel {panel_index + 1}",
                        str(priority_label),
                        Paragraph(xml_escape(str(action_text)), body_style),
                        f"Eff: {panel.get('efficiency', '—')}% Max: {panel.get('max_temp', '—')}°C",
                    ])

                if len(action_rows_s6) > 1:
                    at6 = Table(
                        action_rows_s6,
                        colWidths=[2.5*cm, 2.2*cm, 8.3*cm, 4*cm],
                        repeatRows=1,
                    )
                    at6.setStyle(TableStyle([
                        ("BACKGROUND",     (0, 0), (-1, 0), primary_color),
                        ("TEXTCOLOR",      (0, 0), (-1, 0), colors.white),
                        ("FONTNAME",       (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE",       (0, 0), (-1, -1), _body_fs),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f0fdf4")]),
                        ("GRID",           (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                        ("LEFTPADDING",    (0, 0), (-1, -1), 5),
                        ("RIGHTPADDING",   (0, 0), (-1, -1), 5),
                        ("TOPPADDING",     (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING",  (0, 0), (-1, -1), 4),
                        ("ALIGN",          (0, 0), (-1, 0),  "CENTER"),
                        ("ALIGN",          (0, 1), (-1, -1), "LEFT"),
                        ("ALIGN",          (1, 1), (1, -1),  "CENTER"),
                        ("VALIGN",         (0, 0), (-1, -1), "TOP"),
                        ("WORDWRAP",       (0, 0), (-1, -1), "CJK"),
                    ]))
                    rec_section.append(at6)

            # ST-117: safety note whenever this section has a recommendation.
            if len(rec_section) > 1:
                rec_section.append(Paragraph(
                    f"<b>Safety notice:</b> {RECOMMENDATION_SAFETY_NOTE}",
                    safety_note_style,
                ))

            story.append(KeepTogether(rec_section))

            # ── SECTION 7 — ENGINEER OBSERVATIONS ────────────────────────────
            obs_fields = {
                "Narrative Observations": narrative_html,
                "Severity":               rd.get("severity", ""),
                "Additional Notes":       rd.get("additional_notes", ""),
                "Remarks":                rd.get("remarks", ""),
            }
            has_obs = any(v for v in obs_fields.values())
            if has_obs:
                import re as _re
                # Build observation table with Paragraph cells so text wraps
                obs_header_style = ParagraphStyle(
                    "ObsH", parent=body_style,
                    fontName="Helvetica-Bold",
                    textColor=colors.white,
                    fontSize=_body_fs,
                )
                obs_label_style = ParagraphStyle(
                    "ObsL", parent=body_style,
                    fontName="Helvetica-Bold",
                    fontSize=_body_fs,
                )
                obs_val_style = ParagraphStyle(
                    "ObsV", parent=body_style,
                    fontSize=_body_fs,
                    leading=_body_fs * 1.5,
                    wordWrap="CJK",
                )
                obs_rows = [
                    [
                        Paragraph("Field", obs_header_style),
                        Paragraph("Observation", obs_header_style),
                    ]
                ]
                for label, val in obs_fields.items():
                    if val:
                        plain_val = _re.sub(r"<[^>]+>", " ", str(val))
                        plain_val = _re.sub(r"\s+", " ", plain_val).strip()
                        obs_rows.append([
                            Paragraph(label, obs_label_style),
                            Paragraph(plain_val, obs_val_style),
                        ])
                obs_t = Table(obs_rows, colWidths=[4.5*cm, 12.5*cm])
                obs_t.setStyle(TableStyle([
                    ("BACKGROUND",    (0, 0), (-1, 0),  primary_color),
                    ("FONTSIZE",      (0, 0), (-1, -1), _body_fs),
                    ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f9")]),
                    ("GRID",          (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                    ("LEFTPADDING",   (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING",  (0, 0), (-1, -1), 6),
                    ("TOPPADDING",    (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN",        (0, 0), (-1, -1), "TOP"),
                ]))
                story.append(KeepTogether([
                    Paragraph("7. Engineer Observations", h2_style),
                    obs_t,
                    Spacer(1, 6),
                ]))

            # ── SECTION 8 — EXCLUSIONS ───────────────────────────────────────
            exclusion_flow = [Paragraph("8. Exclusions", h2_style)]
            for line in auto_sections.get("exclusion_lines") or []:
                exclusion_flow.append(Paragraph(xml_text(line), body_style))
            story.append(KeepTogether(exclusion_flow))

            # ── SECTION 9 — SIGN-OFF ──────────────────────────────────────────
            # Use actual drawn lines for signature spaces instead of text underscores
            def _sig_line() -> "HRFlowable":
                return HRFlowable(
                    width="90%", thickness=0.8,
                    color=colors.HexColor("#94a3b8"),
                    spaceAfter=2, spaceBefore=8,
                )

            def _sig_cell(label: str, value: str = "") -> list:
                """Returns a mini-story: value text (if any) then a drawn line."""
                cell_style = ParagraphStyle(
                    "SigCell", parent=body_style,
                    fontSize=_body_fs, leading=_body_fs * 1.4,
                )
                items = []
                if value and value.strip():
                    items.append(Paragraph(value.strip(), cell_style))
                items.append(_sig_line())
                return items

            engineer_date = (rd.get("engineer_updated_at", "") or "")[:10]
            approved_date = (rd.get("approved_at", "") or "")[:10]
            engineer_name = (rd.get("engineer_name", "") or "").strip()
            if not engineer_name:
                sign_ticket = self.db.get(Ticket, inspection.ticket_id)
                engineer_name = (
                    self._resolve_name(
                        getattr(sign_ticket, "assigned_site_engineer_id", None)
                    )
                    or ""
                ).strip()
            approved_by   = (rd.get("approved_by",  "") or "").strip()
            approver_profile = (rd.get("approver_profile") or "").strip()
            if approver_profile:
                approved_by = (
                    f"{approved_by} ({approver_profile})"
                    if approved_by
                    else approver_profile
                )
            approval_hash = (rd.get("report_hash") or "").strip()

            def _signature_mark(signer_name: str, stored: dict | None) -> list:
                """Print a typed name as text. A drawn or uploaded signature stays a picture."""
                record = stored if isinstance(stored, dict) else {}
                method = str(record.get("method") or "").strip().lower()
                typed = str(record.get("text") or "").strip()
                image_key = str(record.get("image_key") or "")
                image_data = str(record.get("image_data") or "")
                use_image = method in {"drawn", "uploaded"} or (not method and not typed)
                if use_image and (image_key or image_data.startswith("data:image/")):
                    try:
                        from reportlab.platypus import Image as _SigImage
                        from reportlab.lib.utils import ImageReader as _SigReader

                        if image_key:
                            raw = minio_download(image_key)
                        else:
                            raw = base64.b64decode(image_data.split(",", 1)[1])
                        buf = _io.BytesIO(raw)
                        width, height = _SigReader(buf).getSize()
                        buf.seek(0)
                        scale = min((4.2 * cm) / width, (1.3 * cm) / height)
                        return [_SigImage(buf, width=width * scale, height=height * scale)]
                    except Exception:
                        logger.exception("Could not draw a stored signature image")
                label = typed or signer_name
                if not label:
                    return _sig_cell("")
                from xml.sax.saxutils import escape as _esc

                mark = ParagraphStyle(
                    "SigMark",
                    parent=body_style,
                    fontName="Helvetica",
                    fontSize=11,
                    leading=14,
                    textColor=colors.HexColor("#1e3a5f"),
                )
                return [Paragraph(_esc(label), mark)]

            engineer_sig = rd.get("engineer_signature")
            approver_sig = rd.get("approver_signature")

            sign_off_data = [
                # Header row
                [
                    Paragraph("Role",      ParagraphStyle("SOH", parent=body_style, fontName="Helvetica-Bold", fontSize=_body_fs, textColor=colors.white)),
                    Paragraph("Name",      ParagraphStyle("SOH", parent=body_style, fontName="Helvetica-Bold", fontSize=_body_fs, textColor=colors.white)),
                    Paragraph("Date",      ParagraphStyle("SOH", parent=body_style, fontName="Helvetica-Bold", fontSize=_body_fs, textColor=colors.white)),
                    Paragraph("Signature", ParagraphStyle("SOH", parent=body_style, fontName="Helvetica-Bold", fontSize=_body_fs, textColor=colors.white)),
                ],
                # Site Engineer row
                [
                    Paragraph("Site Engineer", body_style),
                    _sig_cell("", engineer_name),
                    _sig_cell("", engineer_date),
                    _signature_mark(engineer_name, engineer_sig),
                ],
                # Reviewer row
                [
                    Paragraph("Reviewed By", body_style),
                    _sig_cell("", approved_by),
                    _sig_cell("", approved_date),
                    _signature_mark(approved_by, approver_sig),
                ],
            ]

            so_t = Table(sign_off_data, colWidths=[3.5*cm, 5*cm, 3.5*cm, 5*cm])
            so_t.setStyle(TableStyle([
                ("BACKGROUND",    (0, 0), (-1, 0),  primary_color),
                ("FONTSIZE",      (0, 0), (-1, -1), _body_fs),
                ("ROWBACKGROUNDS",(0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("GRID",          (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                ("LEFTPADDING",   (0, 0), (-1, -1), 6),
                ("RIGHTPADDING",  (0, 0), (-1, -1), 6),
                ("TOPPADDING",    (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
                ("ROWHEIGHT",     (0, 1), (-1, -1), 1.8 * cm),
            ]))
            sign_off_block = [
                Paragraph("9. Sign-Off", h2_style),
                so_t,
            ]
            if approval_hash:
                sign_off_block.append(Spacer(1, 6))
                sign_off_block.append(Paragraph(
                    f"Approval record SHA-256: {approval_hash}",
                    ParagraphStyle(
                        "ApprovalHash",
                        parent=body_style,
                        fontName="Courier",
                        fontSize=8,
                        leading=11,
                    ),
                ))
            if release_checksum:
                sign_off_block.append(Spacer(1, 6))
                sign_off_block.append(Paragraph(
                    f"SHA-256: {release_checksum}",
                    ParagraphStyle(
                        "ReleaseChecksum",
                        parent=body_style,
                        fontName="Courier",
                        fontSize=8,
                        leading=11,
                    ),
                ))
                sign_off_block.append(Paragraph(
                    "This SHA-256 is the checksum of this released PDF with the "
                    "checksum field set to zeros. The file is stored once in "
                    "Object Lock storage and is not rebuilt when it is downloaded.",
                    muted_style,
                ))
            story.append(KeepTogether(sign_off_block))

            story.append(Spacer(1, 12))
            story.append(Paragraph(
                f"Report generated on {self._report_time(inspection, generated_at, timezone_name):%Y-%m-%d %H:%M %Z}",
                ParagraphStyle("GeneratedAt", parent=body_style, fontSize=8, textColor=colors.HexColor("#64748b")),
            ))

            doc.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
            buf.seek(0)
            return buf.read()
        except ImportError:
            # reportlab not installed — return minimal plain-text PDF
            import io as _io
            lines = [
                "%PDF-1.4",
                "1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj",
                "2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj",
                f"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]"
                f"/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj",
                "4 0 obj<</Length 44>>",
                "stream",
                "BT /F1 14 Tf 50 800 Td (Inspection Report) Tj ET",
                "endstream endobj",
                "5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj",
                "xref",
                "0 6",
                "0000000000 65535 f ",
                "trailer<</Size 6/Root 1 0 R>>",
                "startxref",
                "0",
                "%%EOF",
            ]
            return "\n".join(lines).encode("latin-1")

    # ── Preliminary critical-finding alert ───────────────────────────

    _ALERT_DISCLAIMER = (
        "PRELIMINARY FINDING - Subject to revision in the final, approved report."
    )
    _ALERT_VIEW_PERMISSION = "PRELIMINARY_ALERT_VIEW"
    _DEFECT_LABELS = {
        "broken_cracked": "Broken / Cracked",
        "delamination": "Delamination",
        "dusty": "Dusty",
        "normal": "Normal",
    }

    def _assert_preliminary_alert_access(
        self,
        ticket: Ticket,
        current_user: User,
    ) -> None:
        from app.modules.roles.repository import RoleRepository
        if not has_permission(
            self.db,
            current_user,
            "PRELIMINARY_ALERT_SEND",
        ):
            raise HTTPException(
                status_code=403,
                detail="Permission denied.",
            )
        role = (
            RoleRepository(self.db).get_by_id(current_user.role_id)
            if current_user.role_id
            else None
        )
        if role is None or role.is_deleted:
            raise HTTPException(
                status_code=403,
                detail="Invalid user role.",
            )
        # Handles ADMIN, Site Engineer, SITE_ENGINEER, etc.
        role_key = "".join(
            char for char in (role.name or "").upper()
            if char.isalnum()
        )
        if role_key == "ADMIN":
            return
        if role_key == "SITEENGINEER":
            if ticket.assigned_site_engineer_id == current_user.id:
                return
            raise HTTPException(
                status_code=403,
                detail="This ticket is not assigned to you.",
            )
        raise HTTPException(
            status_code=403,
            detail="Not authorized to access preliminary alerts.",
        )

    def _matching_customer_users(self, ticket: Ticket) -> list[User]:
        """
        Customer users allowed to see alerts for this ticket: SAME client AND
        SAME site, not deleted, with an email, holding PRELIMINARY_ALERT_VIEW.
        Used for the email recipients, so emails go to exactly the people who
        can see the alert in the portal.
        """
        from sqlalchemy import select

        from app.core.access import allowed_site_ids
        from app.modules.users.access_scopes import UserAccessScope
        from sqlalchemy import or_
        matching_user_ids = select(UserAccessScope.user_id).where(
            UserAccessScope.client_id == ticket.client_id,
        )
        users = list(
            self.db.scalars(
                select(User).where(
                    or_(User.client_id == ticket.client_id, User.id.in_(matching_user_ids)),
                    User.is_deleted.is_(False),
                    User.email.is_not(None),
                )
            ).all()
        )
        return [
            u for u in users
            if self._is_customer(u)
            and ticket.site_id in allowed_site_ids(self.db, u, ticket.client_id)
            and has_permission(self.db, u, self._ALERT_VIEW_PERMISSION)
        ]

    
    def _build_alert_finding(
        self,
        report_details: dict | None,
        panel_index: int | None,
    ) -> tuple[str, str | None, list[dict], str]:
        """
        Resolve the selected finding from saved AI analysis.
        Only defect classes mapped to an alertable severity
        are permitted. Measurements do not determine severity.
        """
        from math import isfinite

        rd = (
            report_details
            if isinstance(report_details, dict)
            else {}
        )

        raw_panels = rd.get("panels")
        panels = raw_panels if isinstance(raw_panels, list) else []

        if panel_index is not None:
            source = next(
                (
                    p for p in panels
                    if isinstance(p, dict)
                    and p.get("panel_index") == panel_index
                ),
                None,
            )

            if source is None:
                raise HTTPException(
                    status_code=422,
                    detail="The selected panel was not found.",
                )

            location = f"Panel {panel_index + 1}"

        else:
            # Prevent selecting the overall classification
            # to bypass individual panel classifications.
            if panels:
                raise HTTPException(
                    status_code=422,
                    detail="Select an individual panel finding.",
                )

            source = rd.get("image_classification")
            location = None

        if not isinstance(source, dict) or source.get("error"):
            raise HTTPException(
                status_code=422,
                detail="A valid AI finding is required.",
            )

        raw_defect = source.get("defect_class")
        defect = (
            raw_defect.strip().lower()
            if isinstance(raw_defect, str)
            else ""
        )

        severity_info = self._SEVERITY_RANK.get(defect)

        severity = (
            severity_info[1].upper()
            if severity_info is not None
            else "UNKNOWN"
        )

        if severity not in self._ALERTABLE_SEVERITIES:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Only findings classified as CRITICAL "
                    "are eligible for preliminary alerts."
                ),
            )

        title = self._DEFECT_LABELS.get(
            defect,
            defect.replace("_", " ").title(),
        )

        measurements: list[dict] = []

        for key, label in (
            ("max_temp", "Max temperature"),
            ("avg_temp", "Average temperature"),
            ("min_temp", "Min temperature"),
        ):
            value = source.get(key)

            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and isfinite(value)
            ):
                measurements.append({
                    "label": label,
                    "value": round(float(value), 2),
                    "unit": "°C",
                })

        return title, location, measurements, severity


    def trigger_preliminary_alert(
        self,
        inspection_id: UUID,
        data: PreliminaryAlertCreateRequest,
        current_user: User,
    ) -> dict:
        inspection = self.db.scalar(
            select(Inspection)
            .where(
                Inspection.id == inspection_id,
                Inspection.is_deleted.is_(False),
            ).with_for_update()
        )
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        
        ticket = self.db.get(Ticket, inspection.ticket_id)

        if not ticket or ticket.is_deleted:
            raise HTTPException(
                status_code=404,
                detail="Ticket for this inspection not found.",
            )

        self._assert_preliminary_alert_access(
            ticket,
            current_user,
        )

        if inspection.status == "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="This report is already approved; preliminary alerts can no longer be sent.",
            )

        if ticket.client_id is None or ticket.site_id is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This ticket is missing customer or site information. "
                    "Complete the ticket details before sending a "
                    "preliminary alert."
                ),
            )


        title, location, measurements, severity = self._build_alert_finding(
            inspection.report_details,
            data.panel_index,
        )

        sender_name = self._resolve_name(current_user.id) or current_user.email
        now = utc_now()
        sent_at_iso = now.isoformat() if now.tzinfo else now.isoformat() + "Z"

        alert = {
            "alert_id": str(generate_uuid()),
            "severity": severity,
            "finding_title": title,
            "finding_location": location,
            "measurements": measurements,
            "hazard_description": data.hazard_description,
            "immediate_action": data.immediate_action,
            "disclaimer": self._ALERT_DISCLAIMER,
            "triggered_by": sender_name,
            "triggered_by_id": str(current_user.id),
            "triggered_at": sent_at_iso,
        }

        # Capture display values now (rollbacks during email sending expire ORM objects)
        asset_name, asset_code = self._asset_name_code(inspection.asset_id)
        site_name = self._resolve_site_name(ticket.site_id)
        ticket_number = ticket.ticket_number
        inspection_number = inspection.inspection_number
        inspection_pk = inspection.id

        # 1) Append to the alerts list (re-assign so SQLAlchemy sees the change)
        existing = inspection.preliminary_alerts
        existing = existing if isinstance(existing, list) else []
        inspection.preliminary_alerts = [*existing, alert]
        self.repository.update(inspection)

        # 2) Audit log (same transaction)
        ApplicationLogService(self.db).save_log(
            message=f"Preliminary critical alert recorded for inspection {inspection_number}",
            user_name=current_user.email,
            operation=OperationType.CREATE,
            module="INSPECTIONS",
            entity_type="PRELIMINARY_ALERT",
            entity_id=inspection_pk,
            previous_value=None,
            latest_value=json.dumps(alert, default=str),
            changes=None,
        )

        # 3) Queue one email per matching customer user (same transaction)
        sent_at_label = now.strftime("%d %b %Y, %H:%M UTC")
        notifications = []
        for user in self._matching_customer_users(ticket):
            recipient_name = (
                f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email
            )
            subject, body = preliminary_alert_template(
                recipient_name=recipient_name,
                site_name=site_name,
                asset_name=asset_name,
                asset_code=asset_code,
                ticket_number=ticket_number,
                inspection_number=inspection_number,
                finding_title=title,
                finding_location=location,
                measurements=measurements,
                hazard_description=data.hazard_description,
                immediate_action=data.immediate_action,
                sent_by=sender_name,
                sent_at=sent_at_label,
            )
            notifications.append(
                EmailService.queue_email(
                    db=self.db,
                    event_type="PRELIMINARY_ALERT",
                    recipient_email=user.email,
                    subject=subject,
                    body=body,
                    entity_type="INSPECTION",
                    entity_id=inspection_id,
                )
            )

        recipients_count = len(notifications)
        self.db.commit()

        return {
            "alert": alert,
            "recipients_count": recipients_count,
            "emails_sent": 0,
        }

    def get_preliminary_alerts(self, inspection_id: UUID, current_user: User,) -> list[dict]:
        """Staff list: all alerts sent for one inspection, newest first."""
        from sqlalchemy import select
        from sqlalchemy.orm import defer

        inspection = self.db.scalar(
            select(Inspection)
            .options(defer(Inspection.report_details))
            .where(
                Inspection.id == inspection_id,
                Inspection.is_deleted.is_(False),
            )
        )
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        ticket = self.db.get(Ticket, inspection.ticket_id)
        if not ticket or ticket.is_deleted:
            raise HTTPException(
                status_code=404,
                detail="Ticket not found.",
            )
        self._assert_preliminary_alert_access(
            ticket,
            current_user,
        )
        alerts = inspection.preliminary_alerts
        alerts = alerts if isinstance(alerts, list) else []
        return list(reversed([a for a in alerts if isinstance(a, dict)]))

    def get_customer_preliminary_alerts(
        self, current_user: User
    ) -> list[CustomerPreliminaryAlertItem]:
        from sqlalchemy import select, and_, not_
        from sqlalchemy.orm import defer

        if not has_permission(self.db, current_user, self._ALERT_VIEW_PERMISSION):
            return []
        from app.core.access import allowed_client_ids, allowed_site_ids
        granted_clients = allowed_client_ids(self.db, current_user)
        permitted_sites = set()
        for _cid in granted_clients:
            permitted_sites.update(allowed_site_ids(self.db, current_user, _cid))
        if not permitted_sites:
            return []

        stmt = (
            select(Inspection, Ticket)
            .options(defer(Inspection.report_details))
            .join(Ticket, Ticket.id == Inspection.ticket_id)
            .where(
                Ticket.client_id.in_(granted_clients),
                Ticket.site_id.in_(permitted_sites),
                Ticket.is_deleted.is_(False),
                Inspection.is_deleted.is_(False),
                # Keep the alert visible until the approved report
                # has been shared with the customer.
                not_(
                    and_(
                        Inspection.status == "APPROVED",
                        Ticket.status.in_(REPORT_SHARED_STATUSES),
                    )
                ),
                Inspection.preliminary_alerts.is_not(None),
            )
            .order_by(Inspection.created_at.desc())
        )

        items: list[CustomerPreliminaryAlertItem] = []
        for insp, ticket in self.db.execute(stmt).all():
            alerts = insp.preliminary_alerts
            if not isinstance(alerts, list) or not alerts:
                continue
            asset_name, asset_code = self._asset_name_code(insp.asset_id)
            site_name = self._resolve_site_name(ticket.site_id)
            for a in alerts:
                if not isinstance(a, dict):
                    continue
                items.append(
                    CustomerPreliminaryAlertItem(
                        alert_id=a.get("alert_id", ""),
                        inspection_id=insp.id,
                        inspection_number=insp.inspection_number,
                        ticket_number=ticket.ticket_number,
                        asset_name=asset_name,
                        asset_code=asset_code,
                        site_name=site_name,
                        application_type=insp.application_type,
                        finding_title=a.get("finding_title") or "Critical thermal finding",
                        finding_location=a.get("finding_location"),
                        measurements=a.get("measurements") or [],
                        hazard_description=a.get("hazard_description", ""),
                        immediate_action=a.get("immediate_action", ""),
                        disclaimer=a.get("disclaimer") or self._ALERT_DISCLAIMER,
                        sent_by=a.get("triggered_by"),
                        sent_at=a.get("triggered_at") or "",
                    )
                )
        items.sort(key=lambda i: i.sent_at, reverse=True)
        return items


    # =========================================================================
    # REPT-10 — Released version history (immutable + SHA-256 checksum)
    # =========================================================================

    def seal_released_pdf(
        self,
        inspection_id: UUID,
        released_at: datetime,
    ) -> tuple[bytes, str]:
        """Build the PDF once and return (stored bytes, printed SHA-256)."""
        from app.modules.inspections.released_pdf import (
            CHECKSUM_SLOT,
            embed_released_checksum,
        )

        blank = self.generate_pdf_report(
            inspection_id,
            release_checksum=CHECKSUM_SLOT,
            generated_at=released_at,
        )
        try:
            return embed_released_checksum(blank)
        except ValueError as exc:
            raise HTTPException(
                status_code=500,
                detail="The released PDF could not be sealed with its checksum.",
            ) from exc

    def get_released_versions(
        self, inspection_id: UUID
    ) -> list:
        """
        GET /api/inspections/{id}/released-versions
        Returns all released versions for an inspection, newest first.
        Each row carries the SHA-256 checksum of the PDF stored at release time.
        """
        from app.modules.inspections.models import ReleasedReportVersion
        from app.modules.inspections.schemas import ReleasedReportVersionResponse

        insp = self.repository.get_by_id(inspection_id)
        if not insp:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        stmt = (
            select(ReleasedReportVersion)
            .where(ReleasedReportVersion.inspection_id == inspection_id)
        )
        rows = list(self.db.scalars(stmt).all())
        # Sort newest first in Python
        rows.sort(key=lambda r: r.version_number, reverse=True)

        result = []
        for r in rows:
            released_by_name = self._resolve_name(r.released_by)
            supersede_reviewer_name = self._resolve_name(r.supersede_reviewer)
            result.append(
                ReleasedReportVersionResponse(
                    id=r.id,
                    inspection_id=r.inspection_id,
                    version_number=r.version_number,
                    sha256_checksum=r.sha256_checksum,
                    released_at=r.released_at,
                    released_by=r.released_by,
                    released_by_name=released_by_name,
                    superseded_by=r.superseded_by,
                    supersede_reason=r.supersede_reason,
                    supersede_reviewer=r.supersede_reviewer,
                    supersede_reviewer_name=supersede_reviewer_name,
                    superseded_at=r.superseded_at,
                    is_current=r.is_current,
                    pdf_storage_url=r.pdf_storage_url,
                )
            )
        return result

    def supersede_released_version(
        self,
        inspection_id: UUID,
        version_id: UUID,
        reason: str,
        reviewer_user_id: UUID,
        current_user: User,
    ) -> dict:
        """
        POST /api/inspections/{id}/released-versions/{version_id}/supersede

        1. Marks the current version as superseded.
        2. Generates a fresh PDF from the current approved report_details.
        3. Computes SHA-256 of the new PDF.
        4. Creates a new ReleasedReportVersion (is_current=True).
        5. Returns both records.
        """
        from app.modules.inspections.models import ReleasedReportVersion
        from app.modules.inspections.schemas import (
            ReleasedReportVersionResponse,
        )

        insp = self.repository.get_by_id(inspection_id)
        if not insp:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        if insp.status != "APPROVED":
            raise HTTPException(
                status_code=400,
                detail="Only approved inspections can have released versions superseded.",
            )

        # Fetch the version being superseded
        old_ver = self.db.get(ReleasedReportVersion, version_id)
        if not old_ver or old_ver.inspection_id != inspection_id:
            raise HTTPException(status_code=404, detail="Released version not found.")
        if not old_ver.is_current:
            raise HTTPException(
                status_code=400,
                detail="Only the current released version can be superseded.",
            )

        # Verify reviewer exists
        reviewer = self.db.get(User, reviewer_user_id)
        if not reviewer:
            raise HTTPException(status_code=404, detail="Reviewer user not found.")

        now = utc_now()
        new_version_number = old_ver.version_number + 1
        from app.modules.inspections.released_storage import (
            ReleasedReportStorageError,
            store_released_pdf,
        )

        try:
            pdf_bytes, new_checksum = self.seal_released_pdf(
                inspection_id,
                released_at=now,
            )
            storage_url = store_released_pdf(
                pdf_bytes,
                inspection_id,
                new_version_number,
            )
        except ReleasedReportStorageError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        old_ver.is_current = False
        old_ver.superseded_at = now
        old_ver.supersede_reason = reason
        old_ver.supersede_reviewer = reviewer_user_id

        new_ver = ReleasedReportVersion(
            inspection_id=inspection_id,
            version_number=new_version_number,
            sha256_checksum=new_checksum,
            released_at=now,
            released_by=current_user.id,
            is_current=True,
            supersede_reason=reason,
            supersede_reviewer=reviewer_user_id,
            pdf_storage_url=storage_url,
        )
        self.db.add(new_ver)
        self.db.flush()
        old_ver.superseded_by = new_ver.id
        self.db.commit()
        self.db.refresh(old_ver)
        self.db.refresh(new_ver)

        def _to_resp(r: ReleasedReportVersion) -> ReleasedReportVersionResponse:
            return ReleasedReportVersionResponse(
                id=r.id,
                inspection_id=r.inspection_id,
                version_number=r.version_number,
                sha256_checksum=r.sha256_checksum,
                released_at=r.released_at,
                released_by=r.released_by,
                released_by_name=self._resolve_name(r.released_by),
                superseded_by=r.superseded_by,
                supersede_reason=r.supersede_reason,
                supersede_reviewer=r.supersede_reviewer,
                supersede_reviewer_name=self._resolve_name(r.supersede_reviewer),
                superseded_at=r.superseded_at,
                is_current=r.is_current,
                pdf_storage_url=r.pdf_storage_url,
            )

        return {
            "superseded_version": _to_resp(old_ver),
            "new_version": _to_resp(new_ver),
        }

    def download_released_version_pdf(
        self,
        inspection_id: UUID,
        version_id: UUID,
        current_user: User,
    ) -> tuple[bytes, str]:
        """
        GET /api/inspections/{id}/released-versions/{version_id}/download
        Returns this version's PDF every time. Does not create a new version.
        If the file was never stored, it is saved onto this same version, then downloaded.
        """
        from app.modules.inspections.models import ReleasedReportVersion
        from app.modules.inspections.released_pdf import verify_released_checksum
        from app.modules.inspections.released_storage import (
            ReleasedReportStorageError,
            read_released_pdf,
            store_released_pdf,
        )

        insp = self.repository.get_by_id(inspection_id)
        if not insp:
            raise HTTPException(status_code=404, detail="Inspection not found.")

        ver = self.db.get(ReleasedReportVersion, version_id)
        if not ver or ver.inspection_id != inspection_id:
            raise HTTPException(status_code=404, detail="Released version not found.")

        pdf_bytes: bytes | None = None
        if ver.pdf_storage_url:
            try:
                pdf_bytes = read_released_pdf(ver.pdf_storage_url)
            except ReleasedReportStorageError:
                pdf_bytes = None

        if pdf_bytes is None:
            try:
                pdf_bytes, checksum = self.seal_released_pdf(
                    inspection_id,
                    released_at=ver.released_at,
                )
                storage_url = store_released_pdf(
                    pdf_bytes,
                    inspection_id,
                    ver.version_number,
                )
            except ReleasedReportStorageError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            ver.pdf_storage_url = storage_url
            if not ver.sha256_checksum or not verify_released_checksum(
                pdf_bytes, ver.sha256_checksum
            ):
                ver.sha256_checksum = checksum
            self.db.commit()
            self.db.refresh(ver)

        checksum_prefix = (ver.sha256_checksum or "")[:8]
        filename = (
            f"ThermalAI_Report_{insp.inspection_number}"
            f"_v{ver.version_number}_{checksum_prefix}.pdf"
        )
        return pdf_bytes, filename

    # =========================================================================
    # REPT-08 — Asset trend report (degradation + recurring hotspot tracking)
    # =========================================================================

    def get_asset_trend_report(
        self,
        asset_id: UUID,
        from_date=None,
        to_date=None,
    ):
        """
        GET /api/reports/trend?asset_id=...&from_date=...&to_date=...

        Aggregates all APPROVED inspections for the given asset into:
        - Per-cycle data points (efficiency, temperature, severity counts)
        - Recurring hotspot list (panels flagged in 2+ cycles)
        """
        from datetime import datetime as dt
        from app.modules.inspections.schemas import (
            AssetTrendReport,
            TrendCycleDataPoint,
            RecurringHotspot,
        )

        asset = self.db.get(Asset, asset_id)
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found.")

        # Fetch all approved inspections for this asset, ordered by date
        stmt = (
            select(Inspection)
            .where(
                Inspection.asset_id == asset_id,
                Inspection.status == "APPROVED",
                Inspection.is_deleted.is_(False),
            )
        )
        inspections = list(self.db.scalars(stmt).all())
        # Sort in Python to avoid MySQL sort-buffer overflow on large JSON columns
        inspections.sort(key=lambda i: i.inspection_number)

        # Apply optional date filters
        if from_date:
            inspections = [
                i for i in inspections
                if i.updated_at and i.updated_at >= from_date
            ]
        if to_date:
            inspections = [
                i for i in inspections
                if i.updated_at and i.updated_at <= to_date
            ]

        if not inspections:
            raise HTTPException(
                status_code=404,
                detail="No approved inspection cycles found for this asset.",
            )

        cycles: list[TrendCycleDataPoint] = []
        # panel_index → list of (cycle_label, defect_class, severity, max_temp)
        panel_history: dict[int, list[dict]] = {}

        for insp in inspections:
            rd = insp.report_details or {}
            inspected_at = insp.updated_at or insp.created_at

            # Format cycle label e.g. "Nov 26"
            cycle_label = inspected_at.strftime("%b %y") if inspected_at else "—"

            # Extract panel-level data
            panels: list[dict] = rd.get("panels") or []
            critical_count = 0
            major_count = 0
            minor_count = 0
            efficiencies: list[float] = []
            max_temps: list[float] = []
            avg_temps: list[float] = []

            # Severity mapping from defect class
            severity_rank = {
                "critical": "Critical",
                "major": "Major",
                "minor": "Minor",
                "advisory": "Advisory",
            }

            for p in panels:
                sev = str(p.get("severity") or "").lower()
                if sev == "critical":
                    critical_count += 1
                elif sev == "major":
                    major_count += 1
                elif sev == "minor":
                    minor_count += 1

                eff = p.get("efficiency")
                if eff is not None:
                    try:
                        efficiencies.append(float(eff))
                    except (TypeError, ValueError):
                        pass

                mx = p.get("max_temp")
                if mx is not None:
                    try:
                        max_temps.append(float(mx))
                    except (TypeError, ValueError):
                        pass

                av = p.get("avg_temp")
                if av is not None:
                    try:
                        avg_temps.append(float(av))
                    except (TypeError, ValueError):
                        pass

                # Build panel history for recurring hotspot detection
                pi = p.get("panel_index")
                if pi is not None:
                    dc = p.get("defect_class") or p.get("override_defect_class")
                    if dc and dc.lower() not in ("normal", "clean", ""):
                        if pi not in panel_history:
                            panel_history[pi] = []
                        panel_history[pi].append({
                            "cycle_label": cycle_label,
                            "defect_class": dc,
                            "severity": sev,
                            "max_temp": max_temps[-1] if max_temps else None,
                        })

            # Overall image classification fallback
            img_cls = rd.get("image_classification") or {}
            overall_defect = img_cls.get("defect_class")

            cycles.append(
                TrendCycleDataPoint(
                    inspection_id=insp.id,
                    inspection_number=insp.inspection_number,
                    cycle_label=cycle_label,
                    inspected_at=inspected_at,
                    defect_class=overall_defect,
                    avg_efficiency=round(sum(efficiencies) / len(efficiencies), 2) if efficiencies else None,
                    max_temp=round(max(max_temps), 1) if max_temps else None,
                    avg_temp=round(sum(avg_temps) / len(avg_temps), 1) if avg_temps else None,
                    critical_count=critical_count,
                    major_count=major_count,
                    minor_count=minor_count,
                    panels_total=len(panels),
                )
            )

        # Build recurring hotspots (panels flagged in 2+ cycles)
        recurring_hotspots: list[RecurringHotspot] = []
        for pi, history in panel_history.items():
            if len(history) >= 2:
                latest = history[-1]
                recurring_hotspots.append(
                    RecurringHotspot(
                        panel_index=pi,
                        defect_class=latest["defect_class"],
                        occurrence_count=len(history),
                        first_seen=history[0]["cycle_label"],
                        last_seen=latest["cycle_label"],
                        latest_severity=latest["severity"] or None,
                        latest_max_temp=latest["max_temp"],
                    )
                )
        # Sort hotspots by occurrence count descending
        recurring_hotspots.sort(key=lambda h: h.occurrence_count, reverse=True)

        # Efficiency delta: last cycle minus first cycle
        eff_values = [c.avg_efficiency for c in cycles if c.avg_efficiency is not None]
        efficiency_delta = (
            round(eff_values[-1] - eff_values[0], 2)
            if len(eff_values) >= 2 else None
        )

        return AssetTrendReport(
            asset_id=asset_id,
            asset_name=asset.name,
            asset_code=asset.code,
            application_type=inspections[0].application_type,
            total_cycles=len(cycles),
            first_inspected_at=cycles[0].inspected_at if cycles else None,
            last_inspected_at=cycles[-1].inspected_at if cycles else None,
            efficiency_delta=efficiency_delta,
            cycles=cycles,
            recurring_hotspots=recurring_hotspots,
        )
