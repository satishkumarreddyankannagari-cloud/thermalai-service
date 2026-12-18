"""DASH-04 severity roll-up for approved customer-visible inspection snapshots."""

from collections.abc import Iterable
from typing import Literal

Severity = Literal["Critical", "High", "Medium", "Low", "Normal"]
SEVERITIES: tuple[Severity, ...] = ("Critical", "High", "Medium", "Low", "Normal")
ORDER = {value: index for index, value in enumerate(SEVERITIES)}
ALIASES = {value.lower(): value for value in SEVERITIES} | {
    "major": "High",
    "minor": "Medium",
    "advisory": "Low",
}


def worst_severity(values: Iterable[Severity | None]) -> Severity | None:
    return min((value for value in values if value is not None), key=ORDER.__getitem__, default=None)


def report_severity(findings: Iterable[tuple[str, str | None]]) -> Severity | None:
    def classify(defect: str, severity: str | None) -> Severity | None:
        if defect == "normal":
            return "Normal"
        return ALIASES.get((severity or "").strip().lower())

    return worst_severity(classify(defect, severity) for defect, severity in findings)
