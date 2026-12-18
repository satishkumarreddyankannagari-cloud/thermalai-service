import re
import ssl
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Header

from app.core.exceptions import InvalidRoleNameException


def normalize_status(value: str | None) -> str | None:
    if value is None:
        return None

    normalized = value.strip().lower()

    if normalized == "active":
        return "Active"

    if normalized == "inactive":
        return "Inactive"

    raise ValueError("Status must be Active or Inactive")



def normalize_gstin(value: str | None) -> str | None:
    if value is None:
        return None

    value = value.strip().upper()

    if not value:
        return None

    if not re.fullmatch(
        r"\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9]",
        value,
    ):
        raise ValueError("Invalid GSTIN format")

    return value


def normalize_pan(value: str | None) -> str | None:
    if value is None:
        return None

    value = value.strip().upper()

    if not value:
        return None

    if not re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", value):
        raise ValueError("Invalid PAN format")

    return value
def normalize_name(value: str) -> str:
    """
    Normalize a name into uppercase snake_case.
 
 
    Examples:
        "site manager"   -> "SITE_MANAGER"
        "admin"          -> "ADMIN"
        "user.view"      -> "USER_VIEW"
        "user view"      -> "USER_VIEW"
        "  site manager " -> "SITE_MANAGER"
    """
    value = value.strip()
 
    # Replace spaces and dots with underscores
    value = re.sub(r"[.\s]+", "_", value)
 
    # Remove duplicate underscores
    value = re.sub(r"_+", "_", value)
 
    return value.upper()
 
 
def generate_uuid() -> UUID:
    """
    Generate a cryptographically secure UUID4.
 
 
    This UUID is used by application models as the
    primary key value.
    """
    return uuid4()
 
 
def utc_now() -> datetime:
    """
    Return the current UTC time as a naive datetime.
 
 
    The application stores timestamps in MySQL DATETIME
    as UTC values.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create_tls_context(ca_bundle: str | None = None) -> ssl.SSLContext:
    """Create a validated TLS context with an optional approved CA bundle."""
    bundle = ca_bundle.strip() if ca_bundle else ""
    return ssl.create_default_context(cafile=bundle or None)


def now_in_timezone(timezone_name: str | None = None) -> datetime:
    """
    Return the current datetime in the given IANA timezone.
    Falls back to UTC for invalid timezone names.
    """
    if not timezone_name:
        return utc_now()

    return datetime.now(_zoneinfo(timezone_name)).replace(tzinfo=None)
 
 

def validate_timezone(value: str) -> str:
    """
    Validate an IANA timezone name.
    """
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError(
            f"Invalid timezone '{value}'. "
            "Use an IANA timezone such as 'Asia/Kolkata'."
        ) from exc

    return value 
 

 
 
def _zoneinfo(timezone_name: str):
    try:
        return ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return timezone.utc
 
 
def to_timezone(
    value: datetime | None,
    timezone_name: str,
) -> datetime | None:
    """
    Convert a UTC datetime to the requested timezone.
    """
    if value is None:
        return None
 
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
 
    return value.astimezone(_zoneinfo(timezone_name))

DEFAULT_TIMEZONE = "UTC"


 
def get_user_timezone(
    x_timezone: Annotated[str | None, Header()] = None
) -> str:
    return x_timezone or DEFAULT_TIMEZONE


def validate_and_normalize_role_name(value: str) -> str:
    value = value.strip()

    if not value:
        raise InvalidRoleNameException(
            "Role name cannot be empty"
        )

    if not re.fullmatch(r"[A-Za-z]+(?:[ _]+[A-Za-z]+)*", value):
        raise InvalidRoleNameException(
            "Role name must contain only alphabetic characters, "
            "spaces, and underscores"
        )

    return re.sub(r"[ _]+", "_", value).upper()

DELETED_SUFFIX = "_deleted"


def append_deleted_suffix(value: str | None) -> str | None:
    """
    Append _deleted to a value during soft delete.
    """
    if value is None:
        return None

    if value.endswith(DELETED_SUFFIX):
        return value

    return f"{value}{DELETED_SUFFIX}"


def remove_deleted_suffix(value: str | None) -> str | None:
    """
    Remove _deleted from a value during restore.
    """
    if value is None:
        return None

    if value.endswith(DELETED_SUFFIX):
        return value[: -len(DELETED_SUFFIX)]

    return value