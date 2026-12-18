"""
approval_workflow/router.py
────────────────────────────
CRUD endpoints for approval-workflow rules (ST-035 / CONF-06).

All mutating endpoints are Admin-only (require_admin dependency).
GET (list / detail) requires CONFIGURATION_VIEW permission, which the
existing Admin role already holds through its broad permission set.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_admin, require_permission
from app.modules.approval_workflow.schemas import (
    ApprovalWorkflowRuleCreate,
    ApprovalWorkflowRuleResponse,
    ApprovalWorkflowRuleUpdate,
    RuleViolation,
)
from app.modules.approval_workflow.service import ApprovalWorkflowService
from app.modules.users.models import User


router = APIRouter(
    prefix="/api/approval-workflow-rules",
    tags=["Approval Workflow Rules"],
)


def _svc(db: Session = Depends(get_db)) -> ApprovalWorkflowService:
    return ApprovalWorkflowService(db)


# ── Pre-flight check response schema ─────────────────────────────────────────

class ApprovalCheckResponse(BaseModel):
    """
    Result of a pre-flight check for the current reviewer.

    blocked     – True when at least one active rule is triggered and the
                  reviewer's role does not satisfy it.
    violations  – list of the specific rules that would block approval.
    can_approve – convenience inverse of blocked.
    """
    blocked: bool
    can_approve: bool
    violations: list[RuleViolation]


# ── GET /api/approval-workflow-rules ─────────────────────────────────────────

@router.get(
    "",
    response_model=list[ApprovalWorkflowRuleResponse],
    summary="List all approval-workflow rules",
)
def list_rules(
    include_inactive: bool = False,
    current_user: User = Depends(require_permission("APPROVAL_WORKFLOW_RULES_LIST_VIEW")),
    svc: ApprovalWorkflowService = Depends(_svc),
) -> list[ApprovalWorkflowRuleResponse]:
    """
    Returns active rules by default.
    Pass ?include_inactive=true to include disabled rules as well.
    """
    return svc.list_rules(include_inactive=include_inactive)


# ── GET /api/approval-workflow-rules/check/{inspection_id} ───────────────────

@router.get(
    "/check/{inspection_id}",
    response_model=ApprovalCheckResponse,
    summary="Pre-flight check: would this reviewer be blocked from approving?",
)
def check_approval(
    inspection_id: UUID,
    current_user: User = Depends(require_permission("APPROVAL_WORKFLOW_RULES_CHECK_DETAILS_VIEW")),
    db: Session = Depends(get_db),
) -> ApprovalCheckResponse:
    """
    Returns immediately without mutating anything.

    The frontend calls this when a report enters PENDING_ADMIN_REVIEW so it
    can show a warning banner *before* the reviewer clicks Approve.
    """
    from app.modules.inspections.models import Inspection

    inspection = db.get(Inspection, inspection_id)
    if not inspection:
        raise HTTPException(status_code=404, detail="Inspection not found.")

    violations = ApprovalWorkflowService(db).evaluate_rules_for_inspection(
        inspection=inspection,
        reviewer=current_user,
    )
    return ApprovalCheckResponse(
        blocked=len(violations) > 0,
        can_approve=len(violations) == 0,
        violations=violations,
    )


# ── GET /api/approval-workflow-rules/{rule_id} ───────────────────────────────

@router.get(
    "/{rule_id}",
    response_model=ApprovalWorkflowRuleResponse,
    summary="Get a single approval-workflow rule",
)
def get_rule(
    rule_id: UUID,
    current_user: User = Depends(require_permission("APPROVAL_WORKFLOW_RULES_DETAILS_VIEW")),
    svc: ApprovalWorkflowService = Depends(_svc),
) -> ApprovalWorkflowRuleResponse:
    return svc.get_rule(rule_id)


# ── POST /api/approval-workflow-rules ────────────────────────────────────────

@router.post(
    "",
    response_model=ApprovalWorkflowRuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new approval-workflow rule (Admin only)",
)
def create_rule(
    payload: ApprovalWorkflowRuleCreate,
    current_user: User = Depends(require_permission("APPROVAL_WORKFLOW_RULES_CREATE")),
    svc: ApprovalWorkflowService = Depends(_svc),
) -> ApprovalWorkflowRuleResponse:
    return svc.create_rule(payload, current_user)


# ── PUT /api/approval-workflow-rules/{rule_id} ───────────────────────────────

@router.put(
    "/{rule_id}",
    response_model=ApprovalWorkflowRuleResponse,
    summary="Update an approval-workflow rule (Admin only)",
)
def update_rule(
    rule_id: UUID,
    payload: ApprovalWorkflowRuleUpdate,
    current_user: User = Depends(require_permission("APPROVAL_WORKFLOW_RULES_UPDATE")),
    svc: ApprovalWorkflowService = Depends(_svc),
) -> ApprovalWorkflowRuleResponse:
    return svc.update_rule(rule_id, payload, current_user)


# ── DELETE /api/approval-workflow-rules/{rule_id} ────────────────────────────

@router.delete(
    "/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete an approval-workflow rule (Admin only)",
)
def delete_rule(
    rule_id: UUID,
    current_user: User = Depends(require_permission("APPROVAL_WORKFLOW_RULES_DELETE")),
    svc: ApprovalWorkflowService = Depends(_svc),
) -> None:
    svc.delete_rule(rule_id, current_user)
