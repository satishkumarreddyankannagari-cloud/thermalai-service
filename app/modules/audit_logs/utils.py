from app.modules.roles.models import Role
import json
from datetime import date, datetime
from enum import Enum
from uuid import UUID
from sqlalchemy.inspection import inspect


def role_to_audit_dict(role: Role) -> dict:
    return {
        "id": str(role.id),
        "name": role.name,
        "description": role.description,
        "created_at": role.created_at.isoformat(),
        "updated_at": role.updated_at.isoformat(),
        "is_deleted": role.is_deleted,
        "deleted_at": (
            role.deleted_at.isoformat()
            if role.deleted_at
            else None
        ),
    }




def calculate_changes(
    previous: str,
    latest: str,
) -> dict:

    previous_data = json.loads(previous)
    latest_data = json.loads(latest)

    ignored_fields = {
        "created_at",
        "updated_at",
    }

    changes = {}

    all_fields = set(previous_data.keys()) | set(latest_data.keys())

    for field in all_fields:

        if field in ignored_fields:
            continue

        old_value = previous_data.get(field)
        new_value = latest_data.get(field)

        if old_value != new_value:
            changes[field] = {
                "previous": old_value,
                "latest": new_value,
            }

    return changes




SENSITIVE_FIELDS = {
    "password",
    "password_hash",
    "hashed_password",
    "salt",
    "token",
    "access_token",
    "refresh_token",
    "secret",
    "api_key",
    "private_key",
}


def model_to_audit_dict(model) -> dict:
    result = {}

    mapper = inspect(model).mapper

    for column in mapper.columns:
        # 🔒 skip sensitive columns entirely
        if column.key.lower() in SENSITIVE_FIELDS:
            continue

        value = getattr(model, column.key)

        if isinstance(value, UUID):
            value = str(value)
        elif isinstance(value, (datetime, date)):
            value = value.isoformat()
        elif isinstance(value, Enum):
            value = value.value

        result[column.key] = value

    return result