"""
approval_workflow/service.py
─────────────────────────────
CRUD + rule-evaluation for approval-workflow rules (ST-035 / CONF-06).

Rule evaluation
───────────────
evaluate_rules_for_inspection(inspection, reviewer_user) → list[RuleViolation]

The method:
  1. Loads every active, non-deleted rule.
  2. Derives a context dict from the inspection (currently: max_severity).
  3. Tests each rule's condition against the context.
  4. For every triggered rule it checks whether the reviewer's role matches the
     required_role_id.  Mismatches are returned as RuleViolation objects.

A non-empty list means the caller (admin_review) must block the approval and
surface the violations as a 403 with an explanatory message.
"""
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.modules.approval_workflow.models import ApprovalWorkflowRule
from app.modules.approval_workflow.schemas import (
    ApprovalWorkflowRuleCreate,
    ApprovalWorkflowRuleResponse,
    ApprovalWorkflowRuleUpdate,
    RuleViolation,
)
from app.modules.inspections.models import Inspection
from app.modules.roles.models import Role
from app.modules.users.models import User


class ApprovalWorkflowService:
    def __init__(self, db: Session) -> None:
        self.db = db

    # ── helpers ───────────────────────────────────────────────────────────────

    def _get_or_404(self, rule_id: UUID) -> ApprovalWorkflowRule:
        rule = self.db.get(ApprovalWorkflowRule, rule_id)
        if not rule or rule.is_deleted:
            raise HTTPException(status_code=404, detail="Approval workflow rule not found.")
        return rule

    def _role_name(self, role_id: UUID) -> str | None:
        role = self.db.get(Role, role_id)
        return role.name if role and not role.is_deleted else None

    def _enrich(self, rule: ApprovalWorkflowRule) -> ApprovalWorkflowRuleResponse:
        return ApprovalWorkflowRuleResponse(
            id=rule.id,
            name=rule.name,
            description=rule.description,
            condition_field=rule.condition_field,
            condition_op=rule.condition_op,
            condition_value=rule.condition_value,
            required_role_id=rule.required_role_id,
            required_role_name=self._role_name(rule.required_role_id),
            is_active=rule.is_active,
            is_deleted=rule.is_deleted,
            created_at=rule.created_at,
            updated_at=rule.updated_at,
            created_by=rule.created_by,
            updated_by=rule.updated_by,
        )

    # ── CRUD ──────────────────────────────────────────────────────────────────

    def list_rules(self, include_inactive: bool = False) -> list[ApprovalWorkflowRuleResponse]:
        stmt = select(ApprovalWorkflowRule).where(
            ApprovalWorkflowRule.is_deleted.is_(False)
        )
        if not include_inactive:
            stmt = stmt.where(ApprovalWorkflowRule.is_active.is_(True))
        stmt = stmt.order_by(ApprovalWorkflowRule.created_at)
        rules = self.db.scalars(stmt).all()
        return [self._enrich(r) for r in rules]

    def get_rule(self, rule_id: UUID) -> ApprovalWorkflowRuleResponse:
        return self._enrich(self._get_or_404(rule_id))

    def create_rule(
        self,
        payload: ApprovalWorkflowRuleCreate,
        current_user: User,
    ) -> ApprovalWorkflowRuleResponse:
        # Validate that the referenced role exists
        role = self.db.get(Role, payload.required_role_id)
        if not role or role.is_deleted:
            raise HTTPException(
                status_code=422,
                detail=f"Role {payload.required_role_id} not found.",
            )

        now = utc_now()
        rule = ApprovalWorkflowRule(
            name=payload.name,
            description=payload.description,
            condition_field=payload.condition_field,
            condition_op=payload.condition_op,
            condition_value=payload.condition_value,
            required_role_id=payload.required_role_id,
            is_active=payload.is_active,
            is_deleted=False,
            created_at=now,
            updated_at=now,
            created_by=current_user.id,
            updated_by=current_user.id,
        )
        self.db.add(rule)
        self.db.commit()
        self.db.refresh(rule)
        return self._enrich(rule)

    def update_rule(
        self,
        rule_id: UUID,
        payload: ApprovalWorkflowRuleUpdate,
        current_user: User,
    ) -> ApprovalWorkflowRuleResponse:
        rule = self._get_or_404(rule_id)

        if payload.required_role_id is not None:
            role = self.db.get(Role, payload.required_role_id)
            if not role or role.is_deleted:
                raise HTTPException(
                    status_code=422,
                    detail=f"Role {payload.required_role_id} not found.",
                )

        updates = payload.model_dump(exclude_unset=True)
        for field, value in updates.items():
            setattr(rule, field, value)
        rule.updated_at = utc_now()
        rule.updated_by = current_user.id

        self.db.commit()
        self.db.refresh(rule)
        return self._enrich(rule)

    def delete_rule(self, rule_id: UUID, current_user: User) -> None:
        rule = self._get_or_404(rule_id)
        rule.is_deleted = True
        rule.deleted_at = utc_now()
        rule.updated_by = current_user.id
        self.db.commit()

    # ── Rule evaluation ───────────────────────────────────────────────────────

    def _extract_context(self, inspection: Inspection) -> dict[str, str]:
        """
        Derive a string-keyed context dict from an inspection for rule matching.

        Supported context keys
        ──────────────────────
        max_severity
            Highest severity found across all report structures:
            • Generic:  findings[].severity / findings[].severity_level
            • Solar:    image_classification.defect_class  (mapped via DEFECT_CLASS_SEVERITY)
                        panels[].defect_class              (same map, highest wins)

        defect_class
            The raw AI defect_class string from solar reports
            (e.g. "broken_cracked", "delamination", "dusty", "normal").
            Empty string for non-solar reports.
        """
        ctx: dict[str, str] = {"max_severity": "", "defect_class": ""}

        details = inspection.report_details or {}

        # Severity priority order (highest first)
        SEVERITY_RANK: dict[str, int] = {
            "CRITICAL": 4,
            "HIGH":     3,   # some legacy entries use HIGH
            "MAJOR":    3,
            "MEDIUM":   2,
            "MINOR":    2,
            "ADVISORY": 1,
            "LOW":      1,
        }

        # Defect-class → severity map (mirrors seed_defect_classes.py)
        DEFECT_CLASS_SEVERITY: dict[str, str] = {
            "broken_cracked": "CRITICAL",
            "delamination":   "MAJOR",
            "dusty":          "MINOR",
            "normal":         "",
        }
        # Also try to load live mapping from DB — reads the new defect_classes
        # table first, falls back to legacy common_config_options gracefully.
        try:
            from app.modules.severity_configuration.models import DefectClass
            from sqlalchemy import select as sa_select
            rows = self.db.scalars(
                sa_select(DefectClass).where(
                    DefectClass.is_active.is_(True),
                )
            ).all()
            for row in rows:
                if row.ai_key and row.default_severity:
                    DEFECT_CLASS_SEVERITY[row.ai_key.strip().lower()] = (
                        row.default_severity.strip().upper()
                    )
        except Exception:  # noqa: BLE001
            # Fall back to legacy common_config_options rows
            try:
                from app.modules.configuration.models import DropdownOption
                from sqlalchemy import select as sa_select
                rows = self.db.scalars(
                    sa_select(DropdownOption).where(
                        DropdownOption.dropdown_key == "defect_class_severity",
                        DropdownOption.is_active.is_(True),
                    )
                ).all()
                for row in rows:
                    if row.value and row.description:
                        DEFECT_CLASS_SEVERITY[row.value.strip().lower()] = (
                            row.description.strip().upper()
                        )
            except Exception:  # noqa: BLE001
                pass  # fall back to hardcoded map

        best_rank = 0
        best_sev = ""
        best_defect_class = ""

        # ── 1. Generic findings[] array ──────────────────────────────────────
        findings = details.get("findings") or []
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            sev_raw = (
                finding.get("severity")
                or finding.get("severity_level")
                or ""
            )
            sev = str(sev_raw).strip().upper()
            rank = SEVERITY_RANK.get(sev, 0)
            if rank > best_rank:
                best_rank = rank
                best_sev = sev

        # ── 2. Solar: image_classification.defect_class ──────────────────────
        cls = details.get("image_classification")
        if isinstance(cls, dict):
            dc = str(cls.get("defect_class") or "").strip().lower()
            if dc:
                best_defect_class = dc  # top-level classification wins
                mapped = DEFECT_CLASS_SEVERITY.get(dc, "")
                rank = SEVERITY_RANK.get(mapped, 0)
                if rank > best_rank:
                    best_rank = rank
                    best_sev = mapped

        # ── 3. Solar: panels[].defect_class ──────────────────────────────────
        panels = details.get("panels") or []
        for panel in panels:
            if not isinstance(panel, dict):
                continue
            dc = str(panel.get("defect_class") or "").strip().lower()
            if not dc:
                continue
            mapped = DEFECT_CLASS_SEVERITY.get(dc, "")
            rank = SEVERITY_RANK.get(mapped, 0)
            if rank > best_rank:
                best_rank = rank
                best_sev = mapped
            # Track the highest-ranked defect_class for the defect_class key
            if rank >= SEVERITY_RANK.get(
                DEFECT_CLASS_SEVERITY.get(best_defect_class, ""), 0
            ):
                best_defect_class = dc

        ctx["max_severity"] = best_sev
        ctx["defect_class"] = best_defect_class
        return ctx

    def _condition_matches(
        self,
        rule: ApprovalWorkflowRule,
        ctx: dict[str, str],
    ) -> bool:
        """Return True when the rule's condition is satisfied by the context."""
        field_value = ctx.get(rule.condition_field, "").strip().upper()
        rule_value = (rule.condition_value or "").strip().upper()

        if rule.condition_op == "eq":
            return field_value == rule_value

        if rule.condition_op == "in":
            allowed = {v.strip() for v in rule_value.split(",") if v.strip()}
            return field_value in allowed

        # Unknown op — treat as non-matching (safe default)
        return False

    def evaluate_rules_for_inspection(
        self,
        inspection: Inspection,
        reviewer: User,
    ) -> list[RuleViolation]:
        """
        Evaluate all active rules against *inspection*.

        Returns a (possibly empty) list of RuleViolation objects — one per rule
        whose condition is triggered but whose required role does not match the
        reviewer's current role.

        The caller is responsible for blocking the action when the list is non-empty.
        """
        # 1. Load active rules
        active_rules: list[ApprovalWorkflowRule] = self.db.scalars(
            select(ApprovalWorkflowRule).where(
                ApprovalWorkflowRule.is_deleted.is_(False),
                ApprovalWorkflowRule.is_active.is_(True),
            )
        ).all()

        if not active_rules:
            return []

        # 2. Build context
        ctx = self._extract_context(inspection)

        # 3. Evaluate each rule
        violations: list[RuleViolation] = []
        for rule in active_rules:
            if not self._condition_matches(rule, ctx):
                continue  # rule not triggered — skip

            # Rule is triggered: check whether reviewer's role satisfies it
            if reviewer.role_id != rule.required_role_id:
                violations.append(
                    RuleViolation(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        required_role_id=rule.required_role_id,
                        required_role_name=self._role_name(rule.required_role_id),
                    )
                )

        return violations
