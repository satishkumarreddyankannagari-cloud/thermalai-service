from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ConfigVersionHistoryItem(BaseModel):  
    version_number: int = Field(..., ge=1)
    operation: str
    changed_at: datetime
    changed_by_user_name: str | None = None
    changed_fields: list[str]
    is_current_version: bool


class ConfigVersionDiffField(BaseModel):
    field: str
    old_value: Any = None
    new_value: Any = None
    status: Literal["ADDED", "REMOVED", "MODIFIED", "UNCHANGED"]


class ConfigVersionDiffResponse(BaseModel):
    from_version: int = Field(..., ge=1)
    to_version: int = Field(..., ge=1)
    diff: list[ConfigVersionDiffField]


class ConfigVersionRestoreResponse(BaseModel):
    message: str
