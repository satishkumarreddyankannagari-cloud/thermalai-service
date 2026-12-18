from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import math
from uuid import UUID, uuid4


CLASSIFIER_VERSION = "1"
CALCULATION_KEY = "panel_max_minus_same_panel_avg"
JOINT_CALCULATION_KEY = "joint_max_minus_legacy_reference"
ACCEPTED_CALCULATION_KEYS = {CALCULATION_KEY, JOINT_CALCULATION_KEY}
SUPPORTED_UNIT = "CELSIUS"


class InvalidThermalSnapshot(ValueError):
    pass


class InvalidAnalysisPayload(ValueError):
    pass


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Expected a finite JSON number.")

    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Expected a finite JSON number.")

    return Decimal(str(value))


def validate_snapshot(snapshot, expected_profile_id=None):
    if snapshot is None:
        if expected_profile_id is not None:
            raise InvalidThermalSnapshot(
                "Assigned profile snapshot is missing."
            )
        return

    try:
        if not isinstance(snapshot, dict):
            raise ValueError("Expected a snapshot object.")

        if (
            type(snapshot.get("snapshot_format_version")) is not int
            or snapshot["snapshot_format_version"] != 1
        ):
            raise ValueError("Unsupported snapshot format.")

        profile_id = UUID(snapshot["profile_id"])
        if (
            expected_profile_id is not None
            and profile_id != UUID(str(expected_profile_id))
        ):
            raise ValueError("Profile identity does not match.")

        if snapshot.get("calculation_key") not in ACCEPTED_CALCULATION_KEYS:
            raise ValueError("Unsupported calculation identifier.")

        if snapshot.get("unit") != SUPPORTED_UNIT:
            raise ValueError("Unsupported unit.")

        for key in (
            "name",
            "classification_scheme",
            "equipment_category",
            "measurement_type",
            "comparison_method",
        ):
            if (
                not isinstance(snapshot.get(key), str)
                or not snapshot[key].strip()
            ):
                raise ValueError(f"Missing {key}.")

        if (
            snapshot.get("edition") is not None
            and not isinstance(snapshot["edition"], str)
        ):
            raise ValueError("Invalid edition.")

        context = snapshot["assignment_context"]
        UUID(context["asset_id"])
        if not isinstance(context.get("equipment_category"), str):
            raise ValueError("Invalid assignment context.")

        bands = snapshot["bands"]
        if not isinstance(bands, list) or not bands:
            raise ValueError("No bands.")

        intervals = []
        priorities = set()
        severities = set()
        identities = set()

        for band in bands:
            if not isinstance(band, dict):
                raise ValueError("Invalid band.")

            identity = UUID(band["id"])
            priority = band["priority"]
            severity = band["severity"]

            if (
                identity in identities
                or type(priority) is not int
                or priority < 1
                or priority in priorities
            ):
                raise ValueError(
                    "Invalid or duplicate band identity/priority."
                )

            if (
                not isinstance(severity, str)
                or not severity.strip()
                or severity.strip().upper() in severities
            ):
                raise ValueError("Invalid or duplicate severity.")

            if (
                not isinstance(band.get("action"), str)
                or not band["action"].strip()
            ):
                raise ValueError("Invalid band action.")

            low = number(band["min_value"])
            high = (
                None
                if band["max_value"] is None
                else number(band["max_value"])
            )

            if low < 0 or (high is not None and high <= low):
                raise ValueError("Invalid bounds.")

            identities.add(identity)
            priorities.add(priority)
            severities.add(severity.strip().upper())
            intervals.append((low, high))

        intervals.sort(key=lambda pair: pair[0])

        for previous, current in zip(intervals, intervals[1:]):
            if previous[1] is None or current[0] < previous[1]:
                raise ValueError("Overlapping bands.")

    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise InvalidThermalSnapshot(
            f"Invalid thermal profile snapshot: {exc}"
        ) from exc


def _input_evidence(value):
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)

    if isinstance(value, dict):
        return {
            key: _input_evidence(item)
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [_input_evidence(item) for item in value]

    return deepcopy(value)


def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None

    if isinstance(value, dict):
        return {
            key: _json_safe(item)
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [_json_safe(item) for item in value]

    return value


def _remove_thermal_fields(value):
    if isinstance(value, dict):
        return {
            key: _remove_thermal_fields(item)
            for key, item in value.items()
            if key not in {
                "thermal_context",
                "thermal_classification",
            }
        }

    if isinstance(value, list):
        return [_remove_thermal_fields(item) for item in value]

    return value


def _classify(panel, snapshot, context):
    result = {
        "status": "NOT_CLASSIFIED",
        "reason": None,
        "severity": None,
        "delta_t": None,
        "unit": SUPPORTED_UNIT,
        "profile_id": snapshot["profile_id"] if snapshot else None,
        "run_id": context["run_id"],
        "classifier_version": CLASSIFIER_VERSION,
        "classified_at": context["classified_at"],
        "measurement_evidence": {
            "max_temp": _input_evidence(panel.get("max_temp")),
            "avg_temp": _input_evidence(panel.get("avg_temp")),
        },
        "matched_band": None,
    }

    if not context["supported_source"]:
        result["reason"] = "UNSUPPORTED_MEASUREMENT_SOURCE"
        return result

    if panel.get("error"):
        result["reason"] = "MEASUREMENT_SOURCE_ERROR"
        return result

    if (
        panel.get("max_temp") is None
        or panel.get("avg_temp") is None
    ):
        result["reason"] = "MISSING_TEMPERATURE"
        return result

    try:
        maximum = number(panel["max_temp"])
        average = number(panel["avg_temp"])
    except ValueError:
        result["reason"] = "INVALID_TEMPERATURE"
        return result

    if maximum < average:
        result["reason"] = "MAX_BELOW_AVERAGE"
        return result

    delta = _exact_difference(maximum, average)
    result["delta_t"] = format(delta, "f")
    return _apply_bands(result, delta, snapshot)


def _exact_difference(maximum, other):
    # Enough precision for exact subtraction of supplied JSON numbers.
    precision = (
        max(maximum.adjusted(), other.adjusted())
        - min(
            maximum.as_tuple().exponent,
            other.as_tuple().exponent,
        )
        + 3
    )
    with localcontext() as arithmetic:
        arithmetic.prec = max(28, precision)
        return maximum - other


def _apply_bands(result, delta, snapshot):
    if snapshot is None:
        result["reason"] = "UNASSIGNED_PROFILE"
        return result

    # Priority is deliberately irrelevant to interval matching.
    for band in snapshot["bands"]:
        low = number(band["min_value"])
        high = (
            None
            if band["max_value"] is None
            else number(band["max_value"])
        )

        if low <= delta and (high is None or delta < high):
            result.update(
                status="CLASSIFIED",
                severity=band["severity"],
                matched_band={
                    "id": band["id"],
                    "severity": band["severity"],
                    "min_value": format(low, "f"),
                    "max_value": (
                        None if high is None else format(high, "f")
                    ),
                    "interval": "MIN_INCLUSIVE_MAX_EXCLUSIVE",
                },
            )
            return result

    result["reason"] = "NO_MATCHING_BAND"
    return result


def _joint_not_classified_reason(reason):
    messages = {
        "UNASSIGNED_PROFILE": "No thermal severity profile is assigned to this inspection. Assign the Joint profile and run analysis again.",
        "UNSUPPORTED_MEASUREMENT_SOURCE": "This measurement source is not supported for joint severity.",
        "MISSING_TEMPERATURE": "The max or legacy reference temperature is missing.",
        "INVALID_TEMPERATURE": "The temperature value is invalid.",
        "MAX_BELOW_REFERENCE": "The max temperature is below the legacy reference.",
        "NO_MATCHING_BAND": "The ΔT does not match any severity band in the profile.",
    }
    return messages.get(reason, f"Not classified: {reason}.")


def _classify_joint_finding(finding, snapshot, context):
    result = {
        "status": "NOT_CLASSIFIED",
        "reason": None,
        "severity": None,
        "delta_t": None,
        "unit": SUPPORTED_UNIT,
        "profile_id": snapshot["profile_id"] if snapshot else None,
        "run_id": context["run_id"],
        "classifier_version": CLASSIFIER_VERSION,
        "classified_at": context["classified_at"],
        "measurement_evidence": {
            "max_temp": _input_evidence(
                finding.get("maximum_temperature_c")
            ),
            "legacy_reference_temp": _input_evidence(
                finding.get("legacy_reference_temperature_c")
            ),
        },
        "matched_band": None,
    }

    if not context["supported_source"]:
        result["reason"] = "UNSUPPORTED_MEASUREMENT_SOURCE"
        return result

    if (
        finding.get("maximum_temperature_c") is None
        or finding.get("legacy_reference_temperature_c") is None
    ):
        result["reason"] = "MISSING_TEMPERATURE"
        return result

    try:
        maximum = number(finding["maximum_temperature_c"])
        reference = number(finding["legacy_reference_temperature_c"])
    except ValueError:
        result["reason"] = "INVALID_TEMPERATURE"
        return result

    if maximum < reference:
        result["reason"] = "MAX_BELOW_REFERENCE"
        return result

    delta = _exact_difference(maximum, reference)
    result["delta_t"] = format(delta, "f")
    return _apply_bands(result, delta, snapshot)



def classify_analysis(
    payload,
    snapshot,
    *,
    service_key,
    image_type,
    image_id,
):
    validate_snapshot(snapshot)
    if snapshot is not None and snapshot["calculation_key"] != CALCULATION_KEY:
        raise InvalidThermalSnapshot("Profile does not match panel analysis.")

    if not isinstance(payload, dict):
        raise InvalidAnalysisPayload("Expected an analysis object.")

    # Upstream AI output cannot supply authoritative thermal evidence.
    fresh = _remove_thermal_fields(payload)

    panels = fresh.get("panels")
    if panels is None:
        panels = []

    if (
        not isinstance(panels, list)
        or any(not isinstance(panel, dict) for panel in panels)
    ):
        raise InvalidAnalysisPayload(
            "Expected a list of panel objects."
        )

    source = (
        service_key.strip().lower(),
        image_type.strip().lower(),
    )

    context = {
        "run_id": str(uuid4()),
        "classifier_version": CLASSIFIER_VERSION,
        "classified_at": datetime.now(timezone.utc).isoformat(),
        "source": {
            "service_key": source[0],
            "image_type": source[1],
            "image_id": str(image_id),
        },
        "supported_source": source == ("solar", "flir"),
        "profile_snapshot": deepcopy(snapshot),
        "panel_count": len(panels),
    }

    output = []
    for panel in panels:
        result = _classify(panel, snapshot, context)

        # MySQL JSON cannot store NaN/Infinity. Their original
        # representation remains in measurement_evidence.
        stored_panel = _json_safe(panel)
        stored_panel["thermal_classification"] = result
        output.append(stored_panel)

    fresh = _json_safe(fresh)
    fresh["panels"] = output
    fresh["thermal_context"] = context
    return fresh


def classify_joint_analysis(payload, snapshot, *, image_id):
    """Classify joint findings by ΔT = max temperature - legacy reference."""
    validate_snapshot(snapshot)
    if snapshot is not None and snapshot["calculation_key"] != JOINT_CALCULATION_KEY:
        raise InvalidThermalSnapshot("Profile does not match joint analysis.")

    if not isinstance(payload, dict):
        raise InvalidAnalysisPayload("Expected an analysis object.")

    fresh = _remove_thermal_fields(payload)
    joint = fresh.get("joint_analysis")
    if not isinstance(joint, dict) or not isinstance(joint.get("findings"), list):
        raise InvalidAnalysisPayload("Expected joint findings.")
    if any(not isinstance(finding, dict) for finding in joint["findings"]):
        raise InvalidAnalysisPayload("Expected joint finding objects.")

    context = {
        "run_id": str(uuid4()),
        "classifier_version": CLASSIFIER_VERSION,
        "classified_at": datetime.now(timezone.utc).isoformat(),
        "source": {
            "service_key": "joints",
            "image_type": "flir",
            "image_id": str(image_id),
        },
        "supported_source": True,
        "profile_snapshot": deepcopy(snapshot),
        "panel_count": len(joint["findings"]),
    }

    output = []
    for finding in joint["findings"]:
        result = _classify_joint_finding(finding, snapshot, context)
        stored = _json_safe(finding)
        stored["severity"] = result["severity"]
        stored["severity_reason"] = (
            f"ΔT {result['delta_t']} °C is in the {result['severity']} band."
            if result["severity"]
            else _joint_not_classified_reason(result["reason"])
        )
        stored["thermal_classification"] = result
        output.append(stored)

    fresh = _json_safe(fresh)
    fresh["joint_analysis"]["findings"] = output
    fresh["thermal_context"] = context
    return fresh
