"""
ST-057 — GET /api/tickets/{ticket_id}/assignee-suggestions

Separate router so the existing tickets/router.py is not modified.
Register it in app/main.py (see integration notes).
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.tickets.suggestion_schemas import (
    AssigneeCandidatesResponse,
    AssigneeSuggestionsResponse,
)
from app.modules.tickets.suggestion_service import (
    AssigneeSuggestionService,
)
from app.modules.users.models import User

router = APIRouter(
    prefix="/api/tickets",
    tags=["Ticket assignment suggestions"],
)


@router.get(
    "/{ticket_id}/assignee-suggestions",
    response_model=AssigneeSuggestionsResponse,
)
def get_assignee_suggestions(
    ticket_id: UUID,
    limit: int = Query(default=3, ge=1, le=10),
    current_user: User = Depends(require_permission("TICKETS_ASSIGN")),
    db: Session = Depends(get_db),
):
    return AssigneeSuggestionService(db).suggest(
        ticket_id=ticket_id,
        limit=limit,
    )


# ST-056 - assignee picker: every active engineer with competency status.
@router.get(
    "/{ticket_id}/assignee-candidates",
    response_model=AssigneeCandidatesResponse,
)
def get_assignee_candidates(
    ticket_id: UUID,
    current_user: User = Depends(require_permission("TICKETS_ASSIGN")),
    db: Session = Depends(get_db),
):
    return AssigneeSuggestionService(db).candidates(ticket_id=ticket_id)