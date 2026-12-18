from uuid import uuid4

import pytest

from app.modules.inspections.thermal_severity_classifier import (
    JOINT_CALCULATION_KEY,
    InvalidThermalSnapshot,
    classify_joint_analysis,
)

BANDS = [
    ("Advisory", 1, 10),
    ("Minor", 10, 22),
    ("Major", 22, 40),
    ("Critical", 40, None),
]


def _snapshot():
    asset_id = str(uuid4())
    return {
        "snapshot_format_version": 1,
        "profile_id": str(uuid4()),
        "name": "Joint test profile",
        "classification_scheme": "INTERNAL",
        "edition": None,
        "equipment_category": "Cable Joint / Termination",
        "measurement_type": "DELTA_T",
        "comparison_method": "JOINT_MAX_MINUS_LEGACY_REFERENCE",
        "unit": "CELSIUS",
        "calculation_key": JOINT_CALCULATION_KEY,
        "assignment_context": {
            "asset_id": asset_id,
            "equipment_category": "Cable Joint / Termination",
        },
        "bands": [
            {
                "id": str(uuid4()),
                "priority": index + 1,
                "severity": severity,
                "min_value": minimum,
                "max_value": maximum,
                "action": f"Action for {severity}",
            }
            for index, (severity, minimum, maximum) in enumerate(BANDS)
        ],
    }


def _payload(maximum, reference):
    return {
        "joint_analysis": {
            "findings": [{
                "location": "joint-1",
                "maximum_temperature_c": maximum,
                "legacy_reference_temperature_c": reference,
            }],
        },
    }


def _classify(maximum, reference):
    result = classify_joint_analysis(
        _payload(maximum, reference), _snapshot(), image_id=uuid4()
    )
    return result["joint_analysis"]["findings"][0]


@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        (1, "Advisory"),
        (9.99, "Advisory"),
        (10, "Minor"),
        (22, "Major"),
        (39.99, "Major"),
        (40, "Critical"),
    ],
)
def test_joint_delta_uses_min_inclusive_max_exclusive_bands(delta, expected):
    finding = _classify(30 + delta, 30)

    assert finding["severity"] == expected


def test_joint_below_lowest_band_is_not_classified():
    finding = _classify(30.5, 30)

    assert finding["severity"] is None
    assert finding["thermal_classification"]["reason"] == "NO_MATCHING_BAND"


def test_joint_without_legacy_reference_is_not_classified():
    finding = _classify(45, None)

    assert finding["severity"] is None
    assert finding["thermal_classification"]["reason"] == "MISSING_TEMPERATURE"


def test_joint_classifier_rejects_solar_profile():
    snapshot = _snapshot()
    snapshot["calculation_key"] = "SOLAR_PANEL_DELTA_T"

    with pytest.raises(InvalidThermalSnapshot):
        classify_joint_analysis(_payload(45, 30), snapshot, image_id=uuid4())
