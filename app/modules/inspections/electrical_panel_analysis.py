import base64
import binascii
import json
import math
from datetime import datetime, timezone


class InvalidElectricalPanelAnalysis(ValueError):
    pass


COMPONENT_TYPES = (
    "Contactor",
    "Control Panel SMPS",
    "Control Transformer",
    "MCB",
    "PLC",
    "Relay Board",
    "Thermal Relay",
    "VFD",
)

_ADVISORIES = {
    "Corrective measures required immediately": "Immediate action",
    "Corrective measures required ASAP": "Action ASAP",
    "Corrective measures required on a priority schedulling basis": "Priority schedule",
    "System looks fine in this schedule": "No action indicated by the model",
}


def map_electrical_panel_analysis(payload):
    if not isinstance(payload, dict) or payload.get("is_flir") is not True:
        raise InvalidElectricalPanelAnalysis("Expected a valid FLIR analysis.")
    if len(json.dumps(payload)) > 8_000_000:
        raise InvalidElectricalPanelAnalysis("Electrical panel analysis exceeds the supported size.")
    components = payload.get("components")
    if not isinstance(components, list) or not components:
        raise InvalidElectricalPanelAnalysis("No electrical components were returned.")
    if len(components) > 500:
        raise InvalidElectricalPanelAnalysis("Too many electrical components were returned.")

    def number(value, field, *, optional=False, low=None, high=None):
        if value is None and optional:
            return None
        if type(value) not in (int, float):
            raise InvalidElectricalPanelAnalysis(f"Invalid {field}.")
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise InvalidElectricalPanelAnalysis(f"Invalid {field}.")
        if low is not None and value < low or high is not None and value > high:
            raise InvalidElectricalPanelAnalysis(f"Invalid {field}.")
        return value

    def image(value):
        if value is None:
            return None
        if not isinstance(value, str) or len(value) > 1_000_000:
            raise InvalidElectricalPanelAnalysis("Invalid analysis image.")
        try:
            decoded = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise InvalidElectricalPanelAnalysis("Invalid analysis image.") from exc
        if not decoded.startswith(b"\xff\xd8\xff") or not decoded.endswith(b"\xff\xd9"):
            raise InvalidElectricalPanelAnalysis("Invalid analysis image.")
        return value

    def histogram(value):
        if value is None:
            return None
        if not isinstance(value, dict):
            raise InvalidElectricalPanelAnalysis("Invalid temperature histogram.")
        edges, counts = value.get("edges"), value.get("counts")
        if not isinstance(edges, list) or not isinstance(counts, list) or len(counts) != 20 or len(edges) != 21:
            raise InvalidElectricalPanelAnalysis("Invalid temperature histogram.")
        if any(type(count) is not int or count < 0 for count in counts):
            raise InvalidElectricalPanelAnalysis("Invalid temperature histogram.")
        edges = [number(edge, "histogram edge") for edge in edges]
        if any(a >= b for a, b in zip(edges, edges[1:])):
            raise InvalidElectricalPanelAnalysis("Invalid temperature histogram.")
        return {"edges": edges, "counts": counts}

    def surface(value):
        if value is None:
            return None
        if not isinstance(value, list) or not 1 <= len(value) <= 40:
            raise InvalidElectricalPanelAnalysis("Invalid thermal surface.")
        if not all(isinstance(row, list) and 1 <= len(row) <= 40 for row in value):
            raise InvalidElectricalPanelAnalysis("Invalid thermal surface.")
        if len({len(row) for row in value}) != 1:
            raise InvalidElectricalPanelAnalysis("Invalid thermal surface.")
        return [[number(cell, "surface temperature") for cell in row] for row in value]

    ambient = number(payload.get("ambient_min_temp"), "ambient temperature", optional=True)
    findings = []
    for index, component in enumerate(components):
        if not isinstance(component, dict):
            raise InvalidElectricalPanelAnalysis("Invalid electrical component.")
        component_type = component.get("label")
        if component_type not in COMPONENT_TYPES:
            raise InvalidElectricalPanelAnalysis("Unknown electrical component type.")
        raw_advisory = component.get("health")
        if raw_advisory is not None and raw_advisory not in _ADVISORIES:
            raise InvalidElectricalPanelAnalysis("Unknown model health advisory.")
        findings.append({
            "component_index": index,
            "component_type": component_type,
            "classification_confidence": number(
                component.get("confidence"),
                "classification confidence",
                optional=True,
                low=0,
                high=1,
            ),
            "maximum_temperature_c": number(
                component.get("max_temp"), "maximum temperature", optional=True
            ),
            "minimum_temperature_c": number(
                component.get("min_temp"), "minimum temperature", optional=True
            ),
            "mean_temperature_c": number(
                component.get("mean_temp"), "mean temperature", optional=True
            ),
            "delta_temperature_c": number(
                component.get("delta_t"), "temperature difference", optional=True
            ),
            "model_advisory": _ADVISORIES.get(raw_advisory),
            "crop_image": image(component.get("crop_image")),
            "histogram": histogram(component.get("histogram")),
            "surface": surface(component.get("surface")),
        })

    filename = payload.get("filename")
    if filename is not None and (
        not isinstance(filename, str) or not filename.strip() or len(filename) > 255
    ):
        raise InvalidElectricalPanelAnalysis("Invalid analysis filename.")

    return {
        "image_type": "flir",
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "electrical_panel_analysis": {
            "ambient_minimum_temperature_c": ambient,
            "filename": filename,
            "original_image": image(payload.get("original_image")),
            "annotated_image": image(payload.get("annotated_image")),
            "components": findings,
            "notice": (
                "Component classifications and temperature-based health advisories "
                "are model output and require engineer review. Advisories are not "
                "approved maintenance recommendations."
            ),
        },
    }
