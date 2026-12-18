import base64
import binascii
from datetime import datetime, timezone
import math


class InvalidJointAnalysis(ValueError):
    pass


def map_joint_analysis(payload):
    """Map legacy measurements without presenting them as adjacent-phase results."""
    if not isinstance(payload, dict) or payload.get("workflow") != "joint-detection":
        raise InvalidJointAnalysis("Unexpected joints workflow.")
    rows = payload.get("results")
    images = payload.get("images")
    profile = payload.get("thermal_profile_celsius")
    if not isinstance(rows, list) or not isinstance(images, dict) or not isinstance(profile, list):
        raise InvalidJointAnalysis("Missing joints results, images or profile.")

    def number(value):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise InvalidJointAnalysis("Invalid temperature measurement.")
        return value

    def optional_number(value):
        return None if value is None else number(value)

    findings = []
    locations = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("Location"), str):
            raise InvalidJointAnalysis("Invalid joints result row.")
        location = row["Location"].strip()
        if not location or not (location.startswith("Joint ") or location.startswith("Hotspot ")):
            raise InvalidJointAnalysis("Unknown joints result location.")
        if location in locations:
            raise InvalidJointAnalysis("Duplicate joints result location.")
        locations.add(location)
        findings.append({
            "location": location,
            "detection_type": "joint" if location.startswith("Joint ") else "hotspot",
            "maximum_temperature_c": number(row.get("Max Temp")),
            "legacy_reference_temperature_c": optional_number(row.get("Ref Temp")),
            "legacy_delta_c": optional_number(row.get("Delta T")),
            "adjacent_phase_delta_c": None,
            "severity": None,
            "severity_reason": "Adjacent-phase comparison and validated joint severity rules are unavailable.",
            "time_to_failure": {
                "status": "NOT_ESTIMABLE",
                "reason": "A validated prediction model and required history and design criteria are not available.",
                "range": None,
                "assumptions": [],
            },
        })

    required_images = ("det_image.jpg", "hotspot_thermal.jpg")
    if any(not isinstance(images.get(name), str) or not images[name] for name in required_images):
        raise InvalidJointAnalysis("Missing joints result images.")
    for name in required_images:
        if len(images[name]) > 12 * 1024 * 1024:
            raise InvalidJointAnalysis("Joints result image is too large.")
        try:
            image = base64.b64decode(images[name], validate=True)
        except (ValueError, binascii.Error) as exc:
            raise InvalidJointAnalysis("Invalid joints result image.") from exc
        if not image.startswith(b"\xff\xd8\xff"):
            raise InvalidJointAnalysis("Joints result image is not a JPEG.")

    visuals = payload.get("visuals")
    if "visuals" in payload:
        if not isinstance(visuals, dict) or set(visuals) != locations or len(visuals) > 200:
            raise InvalidJointAnalysis("Joints visualizations do not match result locations.")
        total_size = 0
        for finding in findings:
            visual = visuals[finding["location"]]
            if not isinstance(visual, dict):
                raise InvalidJointAnalysis("Invalid joints visualization.")
            crop = visual.get("crop_image")
            if not isinstance(crop, str) or not crop or len(crop) > 1024 * 1024:
                raise InvalidJointAnalysis("Invalid joints visualization crop.")
            total_size += len(crop)
            if total_size > 12 * 1024 * 1024:
                raise InvalidJointAnalysis("Joints visualization crops are too large.")
            try:
                image = base64.b64decode(crop, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise InvalidJointAnalysis("Invalid joints visualization crop.") from exc
            if not image.startswith(b"\xff\xd8\xff"):
                raise InvalidJointAnalysis("Joints visualization crop is not a JPEG.")
            histogram = visual.get("histogram")
            if not isinstance(histogram, dict):
                raise InvalidJointAnalysis("Invalid joints histogram.")
            edges, counts = histogram.get("edges"), histogram.get("counts")
            if (not isinstance(edges, list) or not isinstance(counts, list)
                    or not 1 <= len(counts) <= 100 or len(edges) != len(counts) + 1):
                raise InvalidJointAnalysis("Invalid joints histogram dimensions.")
            edges = [number(value) for value in edges]
            if (any(left >= right for left, right in zip(edges, edges[1:]))
                    or any(type(value) is not int or value < 0 for value in counts)
                    or sum(counts) == 0):
                raise InvalidJointAnalysis("Invalid joints histogram values.")
            surface = visual.get("surface")
            if surface is not None:
                if (not isinstance(surface, list) or not 2 <= len(surface) <= 40
                        or any(not isinstance(row, list) or not 2 <= len(row) <= 40 for row in surface)
                        or any(len(row) != len(surface[0]) for row in surface)):
                    raise InvalidJointAnalysis("Invalid joints surface dimensions.")
                surface = [[number(value) for value in row] for row in surface]
            finding["visualization"] = {
                "crop_image": crop,
                "histogram": {"edges": edges, "counts": counts},
                "surface": surface,
            }
    return {
        "image_type": "flir",
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
        "joint_analysis": {
            "findings": findings,
            "images": {name: images[name] for name in required_images},
            "thermal_profile_celsius": [number(value) for value in profile],
            "notice": (
                "Experimental output: the legacy reference is not an adjacent-phase "
                "measurement. Recommendations and predictions are not validated."
            ),
        },
    }