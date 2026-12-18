from copy import deepcopy
from decimal import Decimal
import math


class ProtectedThermalMeasurement(ValueError):
    pass

def thermal_classification_summary(value, *, context=None):
    """Project saved data only; never calculate or consult live profiles."""
    if value is None:
        if isinstance(context, dict):
            if context.get("supported_source") is False:
                return {
                    "status": "NOT_CLASSIFIED",
                    "reason": "UNSUPPORTED_MEASUREMENT_SOURCE",
                    "severity": None,
                }
            return {
                "status": "NOT_CLASSIFIED",
                "reason": "THERMAL_RESULT_UNAVAILABLE",
                "severity": None,
            }
        return None

    if isinstance(value, dict):
        status = value.get("status")
        reason = value.get("reason")
        severity = value.get("severity")

        if (
            status == "CLASSIFIED"
            and reason is None
            and isinstance(severity, str)
            and severity.strip()
        ):
            return {
                "status": "CLASSIFIED",
                "reason": None,
                "severity": severity.strip(),
            }

        if (
            status == "NOT_CLASSIFIED"
            and isinstance(reason, str)
            and reason.strip()
        ):
            return {
                "status": "NOT_CLASSIFIED",
                "reason": reason.strip(),
                "severity": None,
            }

    return {
        "status": "NOT_CLASSIFIED",
        "reason": "INVALID_THERMAL_RESULT",
        "severity": None,
    }


def thermal_severity_label(value, *, context=None):
    summary = thermal_classification_summary(value, context=context)

    if summary is None:
        return "Not available"

    if summary["status"] == "CLASSIFIED":
        severity = summary["severity"].strip()
        display_labels = {
            "advisory": "Advisory",
            "minor": "Minor",
            "major": "Major",
            "critical": "Critical",
            "low": "Low",
            "medium": "Medium",
            "high": "High",
        }
        return display_labels.get(severity.casefold(), severity)

    if summary["reason"] == "UNSUPPORTED_MEASUREMENT_SOURCE":
        return "Not applicable"

    return "Not classified"

def public_thermal_view(value):
    """Copy for output only; never persist this redacted copy."""
    if isinstance(value, list):
        return [public_thermal_view(item) for item in value]

    if not isinstance(value, dict):
        return value

    result = {}

    for key, item in value.items():
        if key == "thermal_context":
            continue

        if key == "thermal_classification":
            result[key] = thermal_classification_summary(item)
            continue

        result[key] = public_thermal_view(item)

    return result


def _without_owned_fields(value):
    if isinstance(value, list):
        return [_without_owned_fields(item) for item in value]

    if isinstance(value, dict):
        return {
            key: _without_owned_fields(item)
            for key, item in value.items()
            if key not in {
                "thermal_classification",
                "thermal_context",
                "joint_analysis",
                "joint_review",
                "electrical_panel_analysis",
                "electrical_panel_review",
            }
        }

    return value


def _same_measurement(left, right):
    if (
        type(left) in (int, float)
        and type(right) in (int, float)
        and (
            not isinstance(left, float)
            or math.isfinite(left)
        )
        and (
            not isinstance(right, float)
            or math.isfinite(right)
        )
    ):
        return Decimal(str(left)) == Decimal(str(right))

    return type(left) is type(right) and left == right


def merge_report_patch(existing, patch):
    """Retain backend evidence and the measurements it describes."""
    clean = _without_owned_fields(patch)

    if "thermal_context" in existing and "panels" in clean:
        old_panels = existing.get("panels", [])
        new_panels = clean["panels"]

        if (
            not isinstance(new_panels, list)
            or len(old_panels) != len(new_panels)
        ):
            raise ProtectedThermalMeasurement(
                "Panel membership requires fresh analysis."
            )

        merged_panels = []

        for old, new in zip(old_panels, new_panels):
            if not isinstance(new, dict):
                raise ProtectedThermalMeasurement("Invalid panel.")

            if (
                type(old.get("panel_index"))
                is not type(new.get("panel_index"))
                or old.get("panel_index") != new.get("panel_index")
            ):
                raise ProtectedThermalMeasurement(
                    "Panel order/identity requires fresh analysis."
                )

            for key in ("max_temp", "avg_temp", "min_temp"):
                if not _same_measurement(old.get(key), new.get(key)):
                    raise ProtectedThermalMeasurement(
                        "Temperature changes require fresh analysis."
                    )

            # Submitted thermal fields have already been removed.
            # Restore the complete stored result, not the public summary.
            merged_panels.append({**deepcopy(old), **new})

        clean["panels"] = merged_panels

    return {**deepcopy(existing), **clean}