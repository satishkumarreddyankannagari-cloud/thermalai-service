"""
approval_workflow/seed.py
──────────────────────────
Idempotent seed for the default SRS-based approval-workflow rules.

Rules seeded (based on SRS Section 11 severity bands and CONF-06):
  1. Critical findings  → required role: Admin         (immediate escalation)
  2. Major findings     → required role: Admin         (short-term action)

The seed is role-name-driven: it looks up the role by normalised name so it
works regardless of the UUID assigned in a given deployment.

Run via:
    python -m app.modules.approval_workflow.seed

Or call seed_approval_workflow_rules(db) from any startup / migration script.
"""
from __future__ import annotations

import sys
import os

from datetime import datetime
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.utils import normalize_name, utc_now
from app.modules.approval_workflow.models import ApprovalWorkflowRule
from app.modules.roles.models import Role


# ---------------------------------------------------------------------------
# Default rules (name, condition_field, condition_op, condition_value,
#                required_role_normalised_name)
# ---------------------------------------------------------------------------
DEFAULT_RULES: list[dict] = [
    {
        "name": "Critical findings — requires Admin approval",
        "description": (
            "Any report whose highest finding severity is CRITICAL must be "
            "approved by an Admin. This satisfies the immediate-escalation "
            "requirement in SRS Section 11."
        ),
        "condition_field": "max_severity",
        "condition_op": "eq",
        "condition_value": "CRITICAL",
        "required_role_norm": "ADMIN",
    },
    {
        "name": "Major findings — requires Admin approval",
        "description": (
            "Reports with a Major severity finding must be approved by an Admin. "
            "Addresses the short-term corrective-action tier in SRS Section 11."
        ),
        "condition_field": "max_severity",
        "condition_op": "eq",
        "condition_value": "MAJOR",
        "required_role_norm": "ADMIN",
    },
    {
        "name": "Solar broken/cracked panels — requires Admin approval",
        "description": (
            "Solar inspection reports where the AI has classified panels as "
            "broken_cracked (maps to Critical severity per IEC 62446-3) must "
            "be approved by an Admin before release."
        ),
        "condition_field": "defect_class",
        "condition_op": "eq",
        "condition_value": "BROKEN_CRACKED",
        "required_role_norm": "ADMIN",
    },
]


def seed_approval_workflow_rules(db: Session) -> dict:
    """
    Idempotent: inserts only rules that do not already exist (matched by name).
    Returns a summary dict with created / skipped counts.
    """
    now: datetime = utc_now()

    # Build role lookup map  norm_name → Role
    all_roles: list[Role] = db.scalars(
        select(Role).where(Role.is_deleted.is_(False))
    ).all()
    role_map: dict[str, Role] = {
        normalize_name(r.name): r for r in all_roles
    }

    # Existing rule names (to skip duplicates)
    existing_names: set[str] = {
        r.name
        for r in db.scalars(
            select(ApprovalWorkflowRule).where(
                ApprovalWorkflowRule.is_deleted.is_(False)
            )
        ).all()
    }

    created = 0
    skipped = 0
    missing_roles: list[str] = []

    for spec in DEFAULT_RULES:
        if spec["name"] in existing_names:
            skipped += 1
            continue

        role = role_map.get(spec["required_role_norm"])
        if role is None:
            missing_roles.append(spec["required_role_norm"])
            skipped += 1
            continue

        rule = ApprovalWorkflowRule(
            name=spec["name"],
            description=spec["description"],
            condition_field=spec["condition_field"],
            condition_op=spec["condition_op"],
            condition_value=spec["condition_value"],
            required_role_id=role.id,
            is_active=True,
            is_deleted=False,
            created_at=now,
            updated_at=now,
            created_by=None,
            updated_by=None,
        )
        db.add(rule)
        created += 1

    db.commit()

    return {
        "created": created,
        "skipped": skipped,
        "missing_roles": missing_roles,
    }


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    # Allow running as:  python -m app.modules.approval_workflow.seed
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

    from dotenv import load_dotenv
    load_dotenv()

    from app.core.database import SessionLocal

    db: Session = SessionLocal()
    try:
        result = seed_approval_workflow_rules(db)
        print(f"Approval workflow rules seeded: {result}")
    finally:
        db.close()
