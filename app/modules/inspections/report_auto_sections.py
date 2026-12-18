"""
The technical reviewer should see the camera and calibration actually used,
the ambient conditions recorded with the image, the standard clauses from the
report template linked to this inspection, the assigned inspector's competency,
and every QC rejection with its reason. Nothing here invents a standard that
was not on the template applied to the inspection.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.modules.competencies.eligibility import evaluate_profiles
from app.modules.competencies.models import (
    UserProfessionalProfile,
    UserProfessionalProfileApplicationType,
)
from app.modules.configuration.models import DropdownOption, ThermalCameraProfile
from app.modules.configuration.repository import ThermalCameraProfileRepository
from app.modules.inspection_bulk_upload.models import InspectionBulkUploadImage
from app.modules.inspections.models import Inspection, InspectionReportVersion
from app.modules.report_configuration.models import ReportTemplate
from app.modules.tickets.models import Ticket
from app.modules.users.models import User
from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

_SCOPE_EXCLUSION = (
    "This report covers thermographic findings only. Electrical testing, "
    "mechanical inspection, and soiling assessments beyond optical classification "
    "are outside the scope of this report. Results are based on single-visit "
    "thermal data and may not reflect intermittent faults."
)

_NESTED_KEYS = (
    "camera_metadata",
    "image_metadata",
    "metadata",
    "camera",
    "ambient_conditions",
    "ambient",
    "conditions",
    "params",
    "measurement_params",
    "thermal_metadata",
)

_CAMERA_MAKE_KEYS = ("camera_manufacturer", "camera_make", "make")
_CAMERA_MODEL_KEYS = ("camera_model", "model")
_WIDTH_KEYS = ("resolution_width", "image_width", "width")
_HEIGHT_KEYS = ("resolution_height", "image_height", "height")
_EMISSIVITY_KEYS = ("embedded_emissivity", "emissivity", "effective_emissivity")
_AMBIENT_KEYS = ("ambient_temperature", "ambient_temperature_c", "ambient_temp")
_REFLECTED_KEYS = ("reflected_temperature", "reflected_temperature_c")
_HUMIDITY_KEYS = ("humidity", "humidity_percent", "relative_humidity")
_DISTANCE_KEYS = ("distance", "distance_m", "object_distance")
_WIND_KEYS = ("wind_speed", "wind")
_CAPTURED_KEYS = ("captured_at", "timestamp", "capture_time")
_PROFILE_ID_KEYS = ("camera_profile_id", "selected_camera_id")


def xml_text(value: Any) -> str:
    """Escape text that will be placed in a reportlab Paragraph."""
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def standards_cover_label(sections: dict) -> str:
    clauses = [
        str(item.get("clause") or "").strip()
        for item in (sections.get("standards_profiles") or [])
    ]
    clauses = [clause for clause in clauses if clause]
    if not clauses:
        return "No standard profile applied"
    return " · ".join(clauses)


def _norm(value: str | None) -> str:
    return " ".join((value or "").strip().lower().split())


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _search_maps(report_details: dict | None) -> list[dict]:
    root = _as_dict(report_details)
    maps = [root]
    for key in _NESTED_KEYS:
        nested = root.get(key)
        if isinstance(nested, dict):
            maps.append(nested)
    return maps


def _first(report_details: dict | None, keys: tuple[str, ...]) -> Any:
    for mapping in _search_maps(report_details):
        for key in keys:
            if key in mapping and not _blank(mapping.get(key)):
                return mapping.get(key)
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    number: float | None
    if isinstance(value, Decimal):
        number = float(value)
    elif isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value.replace(",", ""))
        number = float(match.group()) if match else None
    else:
        return None
    if number is None or not math.isfinite(number):
        return None
    return number


def _pos_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _optional_uuid(value: Any) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return UUID(value.strip())
    except ValueError:
        return None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _years_text(value: Any) -> str | None:
    number = _as_float(value)
    if number is None:
        return _text(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.1f}"


def iter_standard_clauses(value: Any) -> list[str]:
    """Flatten a template's standard_clauses into the clauses actually stored."""
    if not value:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, dict):
        value = list(value.values())
    if not isinstance(value, (list, tuple)):
        return []
    clauses: list[str] = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            title = str(item.get("title") or item.get("name") or "").strip()
            content = str(
                item.get("content")
                or item.get("description")
                or item.get("text")
                or item.get("clause")
                or ""
            ).strip()
            text = ": ".join(part for part in (title, content) if part)
        else:
            text = str(item).strip()
        if text:
            clauses.append(text)
    return clauses


def _fill(target: dict, key: str, value: Any) -> None:
    if _blank(target.get(key)) and not _blank(value):
        target[key] = value


def _merged_capture(report_details: dict | None, image_meta: dict | None) -> dict:
    image = _as_dict(image_meta)
    captured = {
        "manufacturer": _text(_first(report_details, _CAMERA_MAKE_KEYS)),
        "model": _text(_first(report_details, _CAMERA_MODEL_KEYS)),
        "width": _pos_int(_first(report_details, _WIDTH_KEYS)),
        "height": _pos_int(_first(report_details, _HEIGHT_KEYS)),
        "emissivity": _as_float(_first(report_details, _EMISSIVITY_KEYS)),
        "ambient_temperature_c": _as_float(_first(report_details, _AMBIENT_KEYS)),
        "reflected_temperature_c": _as_float(_first(report_details, _REFLECTED_KEYS)),
        "humidity_percent": _as_float(_first(report_details, _HUMIDITY_KEYS)),
        "distance_m": _as_float(_first(report_details, _DISTANCE_KEYS)),
        "wind_speed": _text(_first(report_details, _WIND_KEYS)),
        "captured_at": _text(_first(report_details, _CAPTURED_KEYS)),
        "camera_profile_id": _optional_uuid(_first(report_details, _PROFILE_ID_KEYS)),
    }
    _fill(captured, "manufacturer", image.get("manufacturer") or image.get("camera_make"))
    _fill(captured, "model", image.get("model") or image.get("camera_model"))
    _fill(captured, "width", _pos_int(image.get("width") or image.get("resolution_width")))
    _fill(captured, "height", _pos_int(image.get("height") or image.get("resolution_height")))
    _fill(captured, "captured_at", _text(image.get("captured_at")))
    return captured


def _emissivity_source(captured: dict, profile: dict | None) -> tuple[float | None, str | None, str]:
    embedded = captured.get("emissivity")
    if embedded is not None and 0 < embedded <= 1:
        return (
            embedded,
            "embedded",
            "Emissivity was read from the image metadata.",
        )
    default = None if not profile else _as_float(profile.get("default_emissivity"))
    if default is not None and 0 < default <= 1:
        return (
            default,
            "profile_default",
            "No embedded emissivity was recorded. The approved camera profile "
            "default emissivity was applied.",
        )
    if profile:
        return (
            None,
            None,
            "The image matched an approved camera profile. Emissivity was not recorded.",
        )
    return (
        None,
        None,
        "No approved camera profile matched this inspection, and emissivity was not recorded.",
    )


def _resolution(captured: dict, profile: dict | None) -> str | None:
    width = captured.get("width") or (profile or {}).get("resolution_width")
    height = captured.get("height") or (profile or {}).get("resolution_height")
    width = _pos_int(width)
    height = _pos_int(height)
    if width and height:
        return f"{width} x {height}"
    return None


def _norm_reason(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _exclusion_items(report_details: dict, qc_events: list[dict] | None) -> list[dict]:
    items: list[dict] = [
        {
            "kind": "scope",
            "source": "scope",
            "reason": _SCOPE_EXCLUSION,
            "rejected_by": None,
            "rejected_at": None,
            "rejection_type": None,
            "panel_index": None,
        }
    ]
    seen_qc: set[str] = set()
    seen_findings: set[tuple] = set()

    def add(item: dict) -> None:
        reason = " ".join(str(item.get("reason") or "").split())
        if not reason:
            return
        normalized = _norm_reason(reason)
        if item["kind"] == "qc_rejection":
            if normalized in seen_qc:
                return
            seen_qc.add(normalized)
        elif item["kind"] == "finding_rejection":
            finding_key = (normalized, item.get("panel_index"))
            if finding_key in seen_findings:
                return
            seen_findings.add(finding_key)
        item = dict(item)
        item["reason"] = reason
        items.append(item)

    remarks = " ".join(str(report_details.get("rejection_remarks") or "").split())
    if remarks:
        add({
            "kind": "qc_rejection",
            "source": "report_details",
            "reason": remarks,
            "rejected_by": _text(report_details.get("rejected_by")),
            "rejected_at": _text(report_details.get("rejected_at")),
            "rejection_type": _text(report_details.get("rejection_type")),
            "panel_index": None,
        })

    for event in qc_events or []:
        if not isinstance(event, dict):
            continue
        add({
            "kind": "qc_rejection",
            "source": event.get("source") or "report_version",
            "reason": event.get("reason"),
            "rejected_by": _text(event.get("rejected_by")),
            "rejected_at": _text(event.get("rejected_at")),
            "rejection_type": _text(event.get("rejection_type")),
            "panel_index": None,
        })

    reviews = report_details.get("findings_review") or []
    if isinstance(reviews, list):
        for review in reviews:
            if not isinstance(review, dict):
                continue
            if str(review.get("review_decision") or "").strip().lower() != "rejected":
                continue
            try:
                panel_index = int(review.get("panel_index"))
            except (TypeError, ValueError):
                panel_index = None
            note = review.get("review_note") or review.get("note") or review.get("reason")
            reason = " ".join(str(note or "").split()) or (
                "Finding rejected during QC with no reason recorded."
            )
            add({
                "kind": "finding_rejection",
                "source": "findings_review",
                "reason": reason,
                "rejected_by": _text(review.get("reviewed_by")),
                "rejected_at": _text(review.get("reviewed_at")),
                "rejection_type": None,
                "panel_index": panel_index,
            })
    return items


def _exclusion_lines(items: list[dict]) -> list[str]:
    lines: list[str] = []
    type_labels = {
        "draft": "Returned for draft correction",
        "recapture": "Returned for image recapture",
    }
    for item in items:
        if item["kind"] == "scope":
            lines.append(item["reason"])
            continue
        if item["kind"] == "finding_rejection":
            panel = item.get("panel_index")
            prefix = f"Panel {panel + 1}: " if panel is not None else ""
            lines.append(f"{prefix}Excluded after QC. {item['reason']}")
            continue
        label = type_labels.get(item.get("rejection_type") or "", "QC rejection")
        extra: list[str] = []
        if item.get("rejected_by"):
            extra.append(f"Reviewer: {item['rejected_by']}")
        if item.get("rejected_at"):
            extra.append(f"Date: {str(item['rejected_at'])[:10]}")
        suffix = f" ({'; '.join(extra)})" if extra else ""
        lines.append(f"{label}: {item['reason']}{suffix}")
    return lines


def _competence_statement(inspector: dict | None) -> str:
    if not inspector:
        return "No inspector competency record is linked to this inspection."
    name = inspector.get("name") or "The assigned inspector"
    if not inspector.get("eligible"):
        label = inspector.get("status_label") or "Competency is not verified for this inspection."
        return f"{name} is not confirmed for this inspection. {label}"
    types = [t for t in (inspector.get("application_types") or []) if t]
    covered = ", ".join(types) if types else "the inspection application type"
    parts = [f"{name} is verified for {covered}."]
    cert = inspector.get("certification_name")
    level = inspector.get("certification_level")
    org = inspector.get("issuing_organization")
    number = inspector.get("certificate_number")
    expiry = inspector.get("expiry_date")
    cert_bits = [bit for bit in (cert, level) if bit]
    if cert_bits or org or number:
        sentence = "Certification: " + ", ".join(str(bit) for bit in cert_bits if bit)
        if org:
            sentence += f", issued by {org}"
        if number:
            sentence += f", certificate {number}"
        if expiry:
            sentence += f", expiry {expiry}"
        parts.append(sentence + ".")
    if inspector.get("equipment_expertise"):
        parts.append(f"Equipment expertise: {inspector['equipment_expertise']}.")
    years = inspector.get("years_of_experience")
    if years:
        parts.append(f"Experience: {years} years.")
    if inspector.get("electrical_authorization"):
        parts.append(f"Electrical authorization: {inspector['electrical_authorization']}.")
    return " ".join(parts)


def _row(label: str, value: Any) -> dict | None:
    text = _text(value)
    if text is None:
        return None
    return {"label": label, "value": text}


def _methodology_rows(camera: dict, ambient: dict, standards: list[dict]) -> list[dict]:
    rows: list[dict] = []
    camera_name = " ".join(
        part for part in (camera.get("manufacturer"), camera.get("model")) if part
    )
    row = _row("Camera", camera_name or "Not recorded")
    if row:
        rows.append(row)
    for item in (
        _row("Resolution", camera.get("resolution")),
        _row(
            "Emissivity",
            None
            if camera.get("emissivity") is None
            else _emissivity_display(camera),
        ),
        _row("Camera accuracy", camera.get("accuracy")),
        _row("Camera profile", camera.get("profile_name")),
        _row("Calibration", camera.get("calibration_note")),
    ):
        if item:
            rows.append(item)

    ambient_rows = [
        _row(
            "Ambient temperature",
            _with_unit(ambient.get("ambient_temperature_c"), "C"),
        ),
        _row(
            "Reflected temperature",
            _with_unit(ambient.get("reflected_temperature_c"), "C"),
        ),
        _row("Humidity", _with_unit(ambient.get("humidity_percent"), "%")),
        _row("Distance", _with_unit(ambient.get("distance_m"), "m")),
        _row("Wind", ambient.get("wind_speed")),
        _row("Captured at", ambient.get("captured_at")),
    ]
    present = [item for item in ambient_rows if item]
    if present:
        rows.extend(present)
    else:
        rows.append({
            "label": "Ambient conditions",
            "value": "Not recorded with this inspection.",
        })

    if standards:
        for item in standards:
            profile = item.get("profile_name") or "Report template"
            clause = item.get("clause") or ""
            rows.append({
                "label": "Standard profile",
                "value": f"{profile}: {clause}" if clause else profile,
            })
    else:
        rows.append({
            "label": "Standards",
            "value": "No standard profile was applied to this inspection.",
        })
    return rows


def _emissivity_display(camera: dict) -> str:
    value = f"{float(camera['emissivity']):.2f}"
    source = camera.get("emissivity_source")
    if source == "embedded":
        return f"{value} (from image metadata)"
    if source == "profile_default":
        return f"{value} (approved profile default)"
    return value


def _with_unit(value: Any, unit: str) -> str | None:
    number = _as_float(value)
    if number is None:
        return None
    rendered = str(int(number)) if number.is_integer() else f"{number:.1f}"
    return f"{rendered} {unit}"


def _competence_rows(inspector: dict | None, statement: str, status_label: str) -> list[dict]:
    name = (inspector or {}).get("name") or "Not assigned"
    rows = [
        {"label": "Inspector", "value": name},
        {"label": "Competency status", "value": status_label},
    ]
    if not inspector:
        rows.append({"label": "Declaration", "value": statement})
        return rows
    for item in (
        _row("Certification", inspector.get("certification_name")),
        _row("Level", inspector.get("certification_level")),
        _row("Issuing organization", inspector.get("issuing_organization")),
        _row("Certificate number", inspector.get("certificate_number")),
        _row("Expiry", inspector.get("expiry_date")),
        _row("Electrical authorization", inspector.get("electrical_authorization")),
        _row("Equipment expertise", inspector.get("equipment_expertise")),
        _row(
            "Experience",
            None
            if not inspector.get("years_of_experience")
            else f"{inspector['years_of_experience']} years",
        ),
    ):
        if item:
            rows.append(item)
    types = [t for t in (inspector.get("application_types") or []) if t]
    if types:
        rows.append({"label": "Verified for", "value": ", ".join(types)})
    rows.append({"label": "Declaration", "value": statement})
    return rows


def build_report_auto_sections(
    *,
    report_details: dict | None,
    template_name: str | None,
    template_clauses: Any,
    camera_profile: dict | None,
    image_meta: dict | None = None,
    inspector: dict | None = None,
    qc_events: list[dict] | None = None,
) -> dict:
    """Pure assembly. Callers load the database rows and pass them in."""
    details = _as_dict(report_details)
    captured = _merged_capture(details, image_meta)
    profile = camera_profile if isinstance(camera_profile, dict) else None
    emissivity, source, note = _emissivity_source(captured, profile)
    profile_name = None
    if profile:
        profile_name = profile.get("display_name") or " ".join(
            part for part in (profile.get("manufacturer"), profile.get("model")) if part
        ) or None

    manufacturer = captured.get("manufacturer") or (profile or {}).get("manufacturer")
    model = captured.get("model") or (profile or {}).get("model")
    camera = {
        "manufacturer": _text(manufacturer),
        "model": _text(model),
        "resolution": _resolution(captured, profile),
        "emissivity": emissivity,
        "emissivity_source": source,
        "accuracy": _text((profile or {}).get("accuracy")),
        "supported_format": _text((profile or {}).get("supported_format")),
        "profile_name": _text(profile_name),
        "calibration_note": note,
    }
    ambient = {
        "ambient_temperature_c": captured.get("ambient_temperature_c"),
        "reflected_temperature_c": captured.get("reflected_temperature_c"),
        "humidity_percent": captured.get("humidity_percent"),
        "distance_m": captured.get("distance_m"),
        "wind_speed": captured.get("wind_speed"),
        "captured_at": captured.get("captured_at"),
    }
    profile_label = (template_name or "").strip() or "Report template"
    standards = [
        {"profile_name": profile_label, "clause": clause}
        for clause in iter_standard_clauses(template_clauses)
    ]
    exclusions = _exclusion_items(details, qc_events)
    statement = _competence_statement(inspector)
    status_label = (
        (inspector or {}).get("status_label")
        or "No professional competency on record"
    )
    competence = {
        "inspector_name": _text((inspector or {}).get("name")),
        "certification_name": _text((inspector or {}).get("certification_name")),
        "certification_level": _text((inspector or {}).get("certification_level")),
        "issuing_organization": _text((inspector or {}).get("issuing_organization")),
        "certificate_number": _text((inspector or {}).get("certificate_number")),
        "expiry_date": _text((inspector or {}).get("expiry_date")),
        "equipment_expertise": _text((inspector or {}).get("equipment_expertise")),
        "years_of_experience": _text((inspector or {}).get("years_of_experience")),
        "electrical_authorization": _text((inspector or {}).get("electrical_authorization")),
        "verification_status": _text((inspector or {}).get("status")) or "MISSING",
        "eligible": bool(inspector and inspector.get("eligible")),
        "application_types": list((inspector or {}).get("application_types") or []),
        "statement": statement,
    }
    return {
        "camera_calibration": camera,
        "ambient_conditions": ambient,
        "standards_profiles": standards,
        "inspector_competence": competence,
        "exclusions": exclusions,
        "methodology_rows": _methodology_rows(camera, ambient, standards),
        "competence_rows": _competence_rows(inspector, statement, status_label),
        "exclusion_lines": _exclusion_lines(exclusions),
    }


def _profile_dict(profile: ThermalCameraProfile | None) -> dict | None:
    if profile is None or not profile.is_active or not profile.is_approved:
        return None
    return {
        "manufacturer": profile.manufacturer,
        "model": profile.model,
        "resolution_width": profile.resolution_width,
        "resolution_height": profile.resolution_height,
        "default_emissivity": profile.default_emissivity,
        "accuracy": profile.accuracy,
        "supported_format": profile.supported_format,
        "display_name": f"{profile.manufacturer} - {profile.model}",
    }


def _load_camera_profile(db: Session, report_details: dict, captured: dict) -> dict | None:
    profile_id = captured.get("camera_profile_id")
    if profile_id:
        selected = db.get(ThermalCameraProfile, profile_id)
        selected_dict = _profile_dict(selected)
        if selected_dict:
            return selected_dict
    model = captured.get("model")
    if not model:
        return None
    matched = ThermalCameraProfileRepository.find_matching_approved_profile(
        db,
        model=model,
        manufacturer=captured.get("manufacturer"),
        width=captured.get("width"),
        height=captured.get("height"),
    )
    return _profile_dict(matched)


def _latest_image_meta(db: Session, inspection_id: UUID) -> dict | None:
    images = list(
        db.scalars(
            select(InspectionBulkUploadImage).where(
                InspectionBulkUploadImage.inspection_id == inspection_id,
                InspectionBulkUploadImage.is_deleted.is_(False),
            )
        ).all()
    )
    if not images:
        return None

    def rank(row: InspectionBulkUploadImage) -> tuple:
        has_camera = 0 if (row.camera_model or row.camera_make) else 1
        flir = 0 if (row.image_type or "").lower() == "flir" else 1
        stamp = row.created_at.timestamp() if row.created_at else 0
        return (has_camera, flir, -stamp)

    image = min(images, key=rank)
    return {
        "manufacturer": image.camera_make,
        "model": image.camera_model,
        "width": image.width,
        "height": image.height,
        "captured_at": image.captured_at,
    }


def _inspector_pairs(db: Session, user_id: UUID) -> list[tuple[UserProfessionalProfile, str | None]]:
    rows = db.execute(
        select(UserProfessionalProfile, DropdownOption.value)
        .outerjoin(
            DropdownOption,
            DropdownOption.id == UserProfessionalProfile.application_type_id,
        )
        .where(UserProfessionalProfile.user_id == user_id)
    ).all()
    profile_ids = [profile.id for profile, _ in rows]
    skill_names: dict[UUID, list[str | None]] = {}
    if profile_ids:
        for profile_id, name in db.execute(
            select(
                UserProfessionalProfileApplicationType.profile_id,
                DropdownOption.value,
            )
            .outerjoin(
                DropdownOption,
                DropdownOption.id
                == UserProfessionalProfileApplicationType.application_type_id,
            )
            .where(
                UserProfessionalProfileApplicationType.profile_id.in_(profile_ids)
            )
        ).all():
            skill_names.setdefault(profile_id, []).append(name)
    pairs: list[tuple[UserProfessionalProfile, str | None]] = []
    for profile, app_type_name in rows:
        for name in skill_names.get(profile.id) or [app_type_name]:
            pairs.append((profile, name))
    return pairs


def _choose_profile(
    pairs: list[tuple[UserProfessionalProfile, str | None]],
    required: list[str],
    eligible: bool,
) -> UserProfessionalProfile | None:
    if not pairs:
        return None
    required_norm = {_norm(name) for name in required}
    if eligible:
        for profile, name in pairs:
            if profile.verification_status == "VERIFIED" and _norm(name) in required_norm:
                return profile
        for profile, _ in pairs:
            if profile.verification_status == "VERIFIED":
                return profile
    return pairs[0][0]


def _inspector_payload(
    db: Session,
    ticket: Ticket | None,
    inspection: Inspection,
) -> dict | None:
    engineer_id = ticket.assigned_site_engineer_id if ticket else None
    if not engineer_id:
        return None
    user = db.get(User, engineer_id)
    name = None
    if user:
        name = f"{user.first_name or ''} {user.last_name or ''}".strip() or user.email
    raw_types = ticket.application_types if ticket else None
    if not isinstance(raw_types, list) or not raw_types:
        raw_types = [inspection.application_type]
    required = [str(item).strip() for item in raw_types if item and str(item).strip()]
    pairs = _inspector_pairs(db, engineer_id)
    check = evaluate_profiles(
        pairs,
        required,
        check_expiry=False,
    )
    chosen = _choose_profile(pairs, required, check.eligible)
    payload = {
        "name": name,
        "eligible": check.eligible,
        "status": check.status,
        "status_label": check.label,
        "application_types": list(check.application_types),
        "certification_name": None,
        "certification_level": check.certification_level,
        "issuing_organization": None,
        "certificate_number": None,
        "expiry_date": None,
        "equipment_expertise": None,
        "years_of_experience": None,
        "electrical_authorization": None,
    }
    if chosen is None:
        return payload
    payload.update({
        "certification_name": chosen.certification_name,
        "certification_level": chosen.certification_level or check.certification_level,
        "issuing_organization": chosen.issuing_organization,
        "certificate_number": chosen.certificate_number,
        "expiry_date": chosen.expiry_date.isoformat() if chosen.expiry_date else None,
        "equipment_expertise": chosen.equipment_expertise,
        "years_of_experience": _years_text(chosen.years_of_experience),
        "electrical_authorization": chosen.electrical_authorization,
    })
    return payload


def _version_rejections(db: Session, inspection_id: UUID) -> list[dict]:
    versions = list(
        db.scalars(
            select(InspectionReportVersion)
            .options(
                load_only(
                    InspectionReportVersion.version_number,
                    InspectionReportVersion.review_remarks,
                    InspectionReportVersion.reviewed_by,
                    InspectionReportVersion.reviewed_at,
                )
            )
            .where(
                InspectionReportVersion.inspection_id == inspection_id,
                InspectionReportVersion.version_status == "REJECTED",
            )
            .order_by(InspectionReportVersion.version_number)
        ).all()
    )
    events = []
    for version in versions:
        reason = (version.review_remarks or "").strip()
        if not reason:
            continue
        reviewer = db.get(User, version.reviewed_by) if version.reviewed_by else None
        reviewer_name = None
        if reviewer:
            reviewer_name = (
                f"{reviewer.first_name or ''} {reviewer.last_name or ''}".strip()
                or reviewer.email
            )
        events.append({
            "source": f"version {version.version_number}",
            "reason": reason,
            "rejected_by": reviewer_name,
            "rejected_at": version.reviewed_at.isoformat() if version.reviewed_at else None,
            "rejection_type": None,
        })
    return events


def assemble_report_auto_sections(
    db: Session,
    inspection: Inspection,
    report_details: dict | None,
) -> dict:
    """Load the rows this inspection actually used and build the report sections."""
    details = _as_dict(report_details)
    template = (
        db.get(ReportTemplate, inspection.report_template_id)
        if inspection.report_template_id
        else None
    )
    if template is not None and (template.is_deleted or not template.is_active):
        template = None
    ticket = db.get(Ticket, inspection.ticket_id)
    captured = _merged_capture(details, _latest_image_meta(db, inspection.id))
    if ticket is not None and getattr(ticket, "camera_profile_id", None):
        captured["camera_profile_id"] = ticket.camera_profile_id
    return build_report_auto_sections(
        report_details=details,
        template_name=template.name if template else None,
        template_clauses=template.standard_clauses if template else None,
        camera_profile=_load_camera_profile(db, details, captured),
        image_meta={
            "manufacturer": captured.get("manufacturer"),
            "model": captured.get("model"),
            "width": captured.get("width"),
            "height": captured.get("height"),
            "captured_at": captured.get("captured_at"),
        },
        inspector=_inspector_payload(db, ticket, inspection),
        qc_events=_version_rejections(db, inspection.id),
    )
