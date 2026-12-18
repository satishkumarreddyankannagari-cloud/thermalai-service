"""
approval_workflow/schemas.py
─────────────────────────────
Pydantic request / response models for approval-workflow rules (ST-035).
"""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ── Allowed values ────────────────────────────────────────────────────────────

ConditionField = Literal["max_severity"]
"""
The only condition field supported in Phase-1 MVP.
More fields (e.g. application_type, finding_count) can be added here without
any schema migration — the DB stores them as free-text strings.
"""

ConditionOp = Literal["eq", "in"]
"""
eq  → condition_value is a single string compared for equality (case-insensitive).
in  → condition_value is comma-separated; the field value must be one of them.
"""


# ── Base ──────────────────────────────────────────────────────────────────────

class ApprovalWorkflowRuleBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)
    description: str | None = Field(default=None, max_length=1000)

    # Condition
    condition_field: str = Field(..., min_length=1, max_length=100)
    condition_op: str = Field(default="eq", min_length=1, max_length=20)
    condition_value: str = Field(..., min_length=1, max_length=500)

    # Required approver role
    required_role_id: UUID

    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Rule name cannot be blank.")
        return v

    @field_validator("condition_field")
    @classmethod
    def _validate_condition_field(cls, v: str) -> str:
        allowed = {"max_severity", "defect_class"}
        if v.strip().lower() not in allowed:
            raise ValueError(
                f"condition_field must be one of: {', '.join(sorted(allowed))}."
            )
        return v.strip().lower()

    @field_validator("condition_op")
    @classmethod
    def _validate_condition_op(cls, v: str) -> str:
        allowed = {"eq", "in"}
        if v.strip().lower() not in allowed:
            raise ValueError(
                f"condition_op must be one of: {', '.join(sorted(allowed))}."
            )
        return v.strip().lower()

    @field_validator("condition_value")
    @classmethod
    def _normalise_condition_value(cls, v: str) -> str:
        """Strip whitespace around each comma-separated token; uppercase."""
        return ",".join(t.strip().upper() for t in v.split(",") if t.strip())


# ── Create ────────────────────────────────────────────────────────────────────

class ApprovalWorkflowRuleCreate(ApprovalWorkflowRuleBase):
    pass


# ── Update (all fields optional) ─────────────────────────────────────────────

class ApprovalWorkflowRuleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = Field(default=None, max_length=1000)
    condition_field: str | None = Field(default=None, min_length=1, max_length=100)
    condition_op: str | None = Field(default=None, min_length=1, max_length=20)
    condition_value: str | None = Field(default=None, min_length=1, max_length=500)
    required_role_id: UUID | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("Rule name cannot be blank.")
        return v

    @field_validator("condition_field")
    @classmethod
    def _validate_condition_field(cls, v: str | None) -> str | None:
        if v is None:
            return v
        allowed = {"max_severity", "defect_class"}
        if v.strip().lower() not in allowed:
            raise ValueError(
                f"condition_field must be one of: {', '.join(sorted(allowed))}."
            )
        return v.strip().lower()

    @field_validator("condition_op")
    @classmethod
    def _validate_condition_op(cls, v: str | None) -> str | None:
        if v is None:
            return v
        allowed = {"eq", "in"}
        if v.strip().lower() not in allowed:
            raise ValueError(
                f"condition_op must be one of: {', '.join(sorted(allowed))}."
            )
        return v.strip().lower()

    @field_validator("condition_value")
    @classmethod
    def _normalise_condition_value(cls, v: str | None) -> str | None:
        if v is None:
            return v
        return ",".join(t.strip().upper() for t in v.split(",") if t.strip())


# ── Response ──────────────────────────────────────────────────────────────────

class ApprovalWorkflowRuleResponse(ApprovalWorkflowRuleBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    # Denormalised role name for display (resolved by the service layer)
    required_role_name: str | None = None

    is_deleted: bool
    created_at: datetime
    updated_at: datetime
    created_by: UUID | None
    updated_by: UUID | None


# ── Evaluation result (returned from rule-check to admin_review) ──────────────

class RuleViolation(BaseModel):
    """A single rule that the current reviewer does not satisfy."""
    rule_id: UUID
    rule_name: str
    required_role_id: UUID
    required_role_name: str | None
