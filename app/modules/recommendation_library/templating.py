"""Safe placeholder parsing and resolution for approved recommendation text."""

from __future__ import annotations

import re
from math import isfinite
from typing import Any

PLACEHOLDER_PATTERN = re.compile(r"\{([a-zA-Z][a-zA-Z0-9_]*)\}")

PLACEHOLDER_REGISTRY: dict[str, dict[str, str]] = {
    "asset_name": {
        "label": "Asset name",
        "description": "Name of the inspected asset",
    },
    "failure_mode": {
        "label": "Failure mode",
        "description": "Confirmed application-specific failure-mode label",
    },
    "severity": {
        "label": "Severity",
        "description": "Confirmed severity for this finding",
    },
    "min_temp": {
        "label": "Minimum temperature",
        "description": "Measured minimum temperature in °C",
    },
    "avg_temp": {
        "label": "Average temperature",
        "description": "Measured average temperature in °C",
    },
    "max_temp": {
        "label": "Maximum temperature",
        "description": "Measured maximum temperature in °C",
    },
    "delta_t": {
        "label": "Delta-T",
        "description": "Validated temperature difference in °C; requires delta_t_validated=true",
    },
}


def extract_placeholders(template: str) -> list[str]:
    if not isinstance(template, str):
        raise TypeError("Recommendation text must be a string")
    return list(dict.fromkeys(PLACEHOLDER_PATTERN.findall(template)))


def validate_placeholders(template: str) -> list[str]:
    names = extract_placeholders(template)
    remainder = PLACEHOLDER_PATTERN.sub("", template)
    if "{" in remainder or "}" in remainder:
        raise ValueError(
            "Malformed placeholder syntax. Use a complete token such as {delta_t}."
        )
    unknown = sorted(set(names) - set(PLACEHOLDER_REGISTRY))
    if unknown:
        raise ValueError(
            "Unsupported placeholder(s): "
            + ", ".join("{" + name + "}" for name in unknown)
        )
    return names


def _format_value(name: str, value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not isfinite(float(value)):
            return None
        if name in {"min_temp", "avg_temp", "max_temp", "delta_t"}:
            return f"{float(value):.2f}".rstrip("0").rstrip(".")
        return str(value)
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return None


def resolve_template(
    template: str,
    values: dict[str, Any],
) -> tuple[str, list[str]]:
    names = validate_placeholders(template)
    resolved: dict[str, str] = {}
    missing: list[str] = []

    for name in names:
        raw_value = values.get(name)
        if name == "delta_t" and values.get("delta_t_validated") is not True:
            raw_value = None
        formatted = _format_value(name, raw_value)
        if formatted is None:
            missing.append(name)
        else:
            resolved[name] = formatted

    output = template
    for name, value in resolved.items():
        output = output.replace("{" + name + "}", value)
    return output, missing


def placeholder_catalog() -> list[dict[str, str]]:
    return [{"key": key, **value} for key, value in PLACEHOLDER_REGISTRY.items()]
