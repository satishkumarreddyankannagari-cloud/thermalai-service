"""
Dynamic field value validation logic for Thermal AI assets.
Validates incoming asset field values against configured standard and custom field definitions.
"""

from datetime import date, datetime
from typing import Any
from app.core.exceptions import AppException


def parse_field_options(options: Any) -> tuple[list[str], list[str]]:
    """
    Extracts (active_options, all_allowed_options) from various options formats.
    Supports:
    1. {"active": [...], "historical": [...]}
    2. [{"value": "...", "label": "...", "is_active": true/false}]
    3. Flat list ["..."] (all active)
    """
    if not options:
        return [], []

    if isinstance(options, dict):
        active = [str(x) for x in options.get("active", [])]
        historical = [str(x) for x in options.get("historical", [])]
        return active, active + historical

    if isinstance(options, list):
        if options and isinstance(options[0], dict):
            active = [str(opt["value"]) for opt in options if opt.get("is_active", True)]
            all_opts = [str(opt["value"]) for opt in options]
            return active, all_opts
        active = [str(x) for x in options]
        return active, active

    return [], []


def validate_asset_field_value(
    field_key: str,
    field_type: str,
    value: Any,
    is_required: bool = False,
    options: Any = None,
    is_new_selection: bool = True,
) -> Any:
    """
    Validates a single field value against its configuration.
    Returns the cleaned/coerced value or raises AppException(400).

    Args:
        field_key: Programmatic field key (e.g. 'voltage', 'load', 'condition')
        field_type: Data type ('string', 'integer', 'number', 'boolean', 'date', 'select', 'multiselect')
        value: The incoming value to validate
        is_required: Whether the field must be non-empty
        options: Applicable options configuration (dict, list of dicts, or list of strings)
        is_new_selection: If True, enforces active options for select fields.
                          If False, permits historical compatibility options.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        if is_required:
            raise AppException(f"Field '{field_key}' is required.", status_code=400)
        return None

    cleaned_type = field_type.strip().lower()

    if cleaned_type == "string":
        if not isinstance(value, str):
            value = str(value)
        return value.strip()

    elif cleaned_type == "integer":
        if isinstance(value, bool):
            raise AppException(
                f"Field '{field_key}' must be an integer, got boolean.",
                status_code=400,
            )
        try:
            if isinstance(value, str):
                if "." in value:
                    float_val = float(value)
                    if not float_val.is_integer():
                        raise ValueError()
                    int_val = int(float_val)
                else:
                    int_val = int(value.strip())
            elif isinstance(value, float):
                if not value.is_integer():
                    raise ValueError()
                int_val = int(value)
            elif isinstance(value, int):
                int_val = value
            else:
                raise ValueError()
        except (ValueError, TypeError):
            raise AppException(
                f"Field '{field_key}' must be a valid integer, got '{value}'.",
                status_code=400,
            )

        # Enforce 0-100 bounds for load and health_score
        if field_key in {"load", "health_score"}:
            if not 0 <= int_val <= 100:
                raise AppException(
                    f"Field '{field_key}' must be between 0 and 100, got {int_val}.",
                    status_code=400,
                )
        return int_val

    elif cleaned_type == "number":
        try:
            if isinstance(value, bool):
                raise ValueError()
            return float(value)
        except (ValueError, TypeError):
            raise AppException(
                f"Field '{field_key}' must be a valid number, got '{value}'.",
                status_code=400,
            )

    elif cleaned_type == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lower = value.strip().lower()
            if lower in {"true", "1", "yes"}:
                return True
            if lower in {"false", "0", "no"}:
                return False
        raise AppException(
            f"Field '{field_key}' must be a boolean (true/false), got '{value}'.",
            status_code=400,
        )

    elif cleaned_type == "date":
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, str):
            try:
                return date.fromisoformat(value.strip())
            except ValueError:
                raise AppException(
                    f"Field '{field_key}' must be a valid date in YYYY-MM-DD format, got '{value}'.",
                    status_code=400,
                )
        raise AppException(
            f"Field '{field_key}' must be a valid date, got '{value}'.",
            status_code=400,
        )

    elif cleaned_type == "select":
        str_val = str(value).strip()
        active_options, all_options = parse_field_options(options)

        if not all_options:
            return str_val

        if is_new_selection:
            if str_val not in active_options:
                if str_val in all_options:
                    allowed_str = ", ".join(f"'{opt}'" for opt in active_options)
                    raise AppException(
                        f"Value '{str_val}' for '{field_key}' is a retired historical option "
                        f"and cannot be selected for new assignments. "
                        f"Allowed active options: {allowed_str}.",
                        status_code=400,
                    )
                else:
                    allowed_str = ", ".join(f"'{opt}'" for opt in active_options)
                    raise AppException(
                        f"Invalid value '{str_val}' for '{field_key}'. "
                        f"Allowed options: {allowed_str}.",
                        status_code=400,
                    )
        else:
            # Historical read or patch where value is unchanged
            if str_val not in all_options:
                allowed_str = ", ".join(f"'{opt}'" for opt in all_options)
                raise AppException(
                    f"Invalid value '{str_val}' for '{field_key}'. "
                    f"Allowed options: {allowed_str}.",
                    status_code=400,
                )
        return str_val

    elif cleaned_type == "multiselect":
        if isinstance(value, str):
            import json
            try:
                parsed = json.loads(value)
                if isinstance(parsed, list):
                    value = parsed
            except Exception:
                pass
        if not isinstance(value, list):
            raise AppException(
                f"Field '{field_key}' must be a list of values, got {type(value).__name__}.",
                status_code=400,
            )
        active_options, all_options = parse_field_options(options)
        target_options = set(active_options if is_new_selection else all_options)
        cleaned_list = []
        for item in value:
            str_item = str(item).strip()
            if target_options and str_item not in target_options:
                raise AppException(
                    f"Invalid selection '{str_item}' for '{field_key}'. "
                    f"Allowed options: {', '.join(sorted(target_options))}.",
                    status_code=400,
                )
            cleaned_list.append(str_item)
        return cleaned_list

    return value
