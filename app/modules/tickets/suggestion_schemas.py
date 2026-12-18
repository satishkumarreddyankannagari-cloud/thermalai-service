"""
ST-056 / ST-057 - Assignee picker and suggestions: response schemas.

Nothing in the existing tickets/schemas.py is touched.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class AssigneeSuggestionReason(BaseModel):
    # Stable key the UI can use for an icon: "territory" | "competency" | "workload"
    code: str
    # Human-readable text shown on the card, e.g. "Territory match: same city (Hyderabad)"
    label: str
    # positive = good fit, neutral = informational, warning = a drawback
    level: Literal["positive", "neutral", "warning"]


class AssigneeSuggestion(BaseModel):
    rank: int
    engineer_id: UUID
    name: str
    email: str
    city: str | None = None
    state: str | None = None
    open_ticket_count: int
    # 0-100, higher is a better fit
    score: int
    # Always ELIGIBLE (only eligible engineers are suggested)
    competency_status: str
    competency_label: str
    reasons: list[AssigneeSuggestionReason]


class AssigneeSuggestionsResponse(BaseModel):
    ticket_id: UUID
    ticket_number: str
    site_name: str | None = None
    site_city: str | None = None
    site_state: str | None = None
    application_types: list[str] = []
    engineers_considered: int
    engineers_eligible: int = 0
    suggestions: list[AssigneeSuggestion]


class AssigneeCandidate(BaseModel):
    engineer_id: UUID
    name: str
    email: str
    city: str | None = None
    state: str | None = None
    open_ticket_count: int
    eligible: bool
    # ELIGIBLE | NOT_COVERED | NO_CERTIFICATE | EXPIRED | PENDING | NOT_VERIFIED | MISSING
    competency_status: str
    competency_label: str
    certification_level: str | None = None


class AssigneeCandidatesResponse(BaseModel):
    ticket_id: UUID
    ticket_number: str
    application_types: list[str] = []
    current_assignee_id: UUID | None = None
    candidates: list[AssigneeCandidate]
