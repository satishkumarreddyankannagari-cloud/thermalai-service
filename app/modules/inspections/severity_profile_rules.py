from copy import deepcopy
from math import isfinite

CELSIUS_UNIT = "CELSIUS"
CALCULATION_KEY = "panel_max_minus_same_panel_avg"
SNAPSHOT_FORMAT_VERSION = 1

PRE_ANALYSIS_STATUSES = {
    "PENDING",
    "IN_PROGRESS",
    "IMAGE_UPLOADED",
}

RESULT_KEYS = {
    "panels",
    "panels_detected",
    "image_classification",
    "analyzed_at",
    "auto_drafted_at",
}


class ProfileAssignmentError(ValueError):
    pass


def category_key(value: str | None) -> str:
    return (value or "").strip().casefold()


def _number(value, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProfileAssignmentError(f"{field} must be a finite number.")

    try:
        result = float(value)
    except (ValueError, OverflowError):
        raise ProfileAssignmentError(
            f"{field} must be a finite number."
        ) from None

    if not isfinite(result):
        raise ProfileAssignmentError(f"{field} must be a finite number.")

    return result


def build_profile_rules(profile, bands) -> dict:
    if profile.status != "ACTIVE" or profile.is_deleted:
        raise ProfileAssignmentError("Profile is not available.")

    if profile.client_id is not None:
        raise ProfileAssignmentError("Only shared profiles are supported.")

    if not bands:
        raise ProfileAssignmentError("At least one band is required.")

    snapshots = []
    priorities = set()
    severities = set()

    for band in bands:
        priority = band.priority
        severity = (band.severity or "").strip().upper()
        action = (band.action or "").strip()

        if (
            isinstance(priority, bool)
            or not isinstance(priority, int)
            or priority < 1
            or priority in priorities
        ):
            raise ProfileAssignmentError("Invalid or duplicate priority.")

        if not severity or severity in severities:
            raise ProfileAssignmentError("Invalid or duplicate severity.")

        if not action:
            raise ProfileAssignmentError("Band action cannot be blank.")

        minimum = _number(band.min_value, "min_value")
        maximum = (
            None
            if band.max_value is None
            else _number(band.max_value, "max_value")
        )

        if minimum < 0 or (
            maximum is not None and maximum <= minimum
        ):
            raise ProfileAssignmentError("Invalid band bounds.")

        priorities.add(priority)
        severities.add(severity)

        snapshots.append({
            "id": str(band.id),
            "priority": priority,
            "severity": severity,
            "min_value": minimum,
            "max_value": maximum,
            "action": action,
        })

    by_minimum = sorted(snapshots, key=lambda item: item["min_value"])

    for previous, current in zip(by_minimum, by_minimum[1:]):
        if (
            previous["max_value"] is None
            or current["min_value"] < previous["max_value"]
        ):
            raise ProfileAssignmentError("Severity bands overlap.")

    return {
        "profile_id": str(profile.id),
        "name": profile.name,
        "classification_scheme": profile.classification_scheme,
        "edition": profile.edition,
        "equipment_category": profile.equipment_category,
        "measurement_type": profile.measurement_type,
        "comparison_method": profile.comparison_method,
        "unit": profile.unit,
        "client_id": None,
        "source_updated_at": (
            profile.updated_at.isoformat()
            if profile.updated_at is not None
            else None
        ),
        "bands": sorted(snapshots, key=lambda item: item["priority"]),
    }


def assignment_is_locked(inspection, *, has_history: bool) -> bool:
    status = (inspection.status or "").strip().upper().replace(" ", "_")
    details = inspection.report_details

    return (
        inspection.analysis_started_at is not None
        or has_history
        or status not in PRE_ANALYSIS_STATUSES
        or (
            isinstance(details, dict)
            and bool(RESULT_KEYS.intersection(details))
        )
    )


def assert_assignment_context(inspection, asset) -> None:
    snapshot = inspection.severity_profile_snapshot
    if not isinstance(snapshot, dict):
        raise ProfileAssignmentError("The saved assignment is incomplete.")

    if snapshot.get("profile_id") != str(inspection.severity_profile_id):
        raise ProfileAssignmentError("The saved assignment is inconsistent.")

    context = snapshot.get("assignment_context") or {}
    if (
        context.get("asset_id") != str(asset.id)
        or category_key(context.get("equipment_category"))
        != category_key(asset.equipment_category)
    ):
        raise ProfileAssignmentError(
            "The inspection asset or equipment category changed after "
            "profile assignment. Resolve the assignment before analysis."
        )


def apply_assignment(
    inspection,
    *,
    profile_id,
    snapshot: dict,
    actor_id,
    assigned_at,
) -> None:
    inspection.severity_profile_id = profile_id
    inspection.severity_profile_snapshot = deepcopy(snapshot)
    inspection.severity_profile_assigned_at = assigned_at
    inspection.severity_profile_assigned_by = actor_id
    inspection.updated_at = assigned_at

def bind_solar_profile_rules(
    rules: dict,
    asset,
    *,
    measurement_type: str,
    comparison_method: str,
    calculation_key: str = CALCULATION_KEY,
) -> dict:
    """Validate the rules for an analysis type and bind them to an asset."""
    if rules.get("measurement_type") != measurement_type:
        raise ProfileAssignmentError("Unsupported measurement type.")

    if rules.get("comparison_method") != comparison_method:
        raise ProfileAssignmentError("Unsupported comparison method.")

    if rules.get("unit") != CELSIUS_UNIT:
        raise ProfileAssignmentError("Unsupported unit.")

    category = category_key(asset.equipment_category)
    if not category or category != category_key(rules.get("equipment_category")):
        raise ProfileAssignmentError("Equipment category does not match.")

    snapshot = deepcopy(rules)
    snapshot["snapshot_format_version"] = SNAPSHOT_FORMAT_VERSION
    snapshot["calculation_key"] = calculation_key
    snapshot["assignment_context"] = {
        "asset_id": str(asset.id),
        "equipment_category": asset.equipment_category,
    }
    return snapshot


def build_snapshot(
    profile,
    bands,
    asset,
    *,
    measurement_type: str,
    comparison_method: str,
    calculation_key: str = CALCULATION_KEY,
) -> dict:
    rules = build_profile_rules(profile, bands)
    return bind_solar_profile_rules(
        rules,
        asset,
        measurement_type=measurement_type,
        comparison_method=comparison_method,
        calculation_key=calculation_key,
    )

