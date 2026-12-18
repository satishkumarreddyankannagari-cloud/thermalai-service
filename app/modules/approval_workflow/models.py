"""
approval_workflow/models.py
────────────────────────────
ORM model for configurable approval-workflow rules (SRS CONF-06 / ST-035).

A rule binds:
  • a *trigger condition*  (e.g. "severity_level == Critical")
  • a *required approver profile*  (e.g. a specific Role, identified by role_id)

When an Admin submits a review for a PENDING_ADMIN_REVIEW inspection the
service layer evaluates every active rule against the inspection's findings
and blocks the approval if the reviewer's role does not match the required
role of any triggered rule.
"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class ApprovalWorkflowRule(Base):
    """
    One configurable rule that tightens the approval gate.

    Columns
    -------
    id               – PK (UUID binary)
    name             – short human label, e.g. "Critical findings → Tech Reviewer"
    description      – optional notes
    condition_field  – what field to test, e.g. "max_severity"
    condition_op     – comparison operator: "eq" | "in" | "gte" | "lte"
    condition_value  – the value(s) to match, e.g. "CRITICAL" or "CRITICAL,MAJOR"
    required_role_id – FK → roles.id  (the role the reviewer MUST hold)
    is_active        – soft-disable without deleting
    is_deleted       – soft-delete
    deleted_at
    created_at / updated_at / created_by / updated_by  – audit trail
    """

    __tablename__ = "approval_workflow_rules"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )

    name: Mapped[str] = mapped_column(
        String(150), nullable=False
    )

    description: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    # ── Condition ────────────────────────────────────────────────────────────
    # e.g. condition_field="max_severity", condition_op="eq",
    #       condition_value="CRITICAL"
    condition_field: Mapped[str] = mapped_column(
        String(100), nullable=False
    )

    condition_op: Mapped[str] = mapped_column(
        String(20), nullable=False, default="eq"
    )   # "eq" | "in" | "gte" | "lte"

    condition_value: Mapped[str] = mapped_column(
        String(500), nullable=False
    )   # comma-separated for "in", single value for the rest

    # ── Required approver role ────────────────────────────────────────────────
    required_role_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("roles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    # ── Status ────────────────────────────────────────────────────────────────
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )

    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    # ── Audit ─────────────────────────────────────────────────────────────────
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False
    )

    created_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )

    updated_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
