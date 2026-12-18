from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.modules.search.client import get_search_client
from app.modules.search.schemas import SearchResponse
from app.modules.search.service import SearchService
from app.modules.users.models import User

router = APIRouter(prefix="/api/search", tags=["Search"])


@router.get(
    "",
    response_model=SearchResponse,
    responses={422: {"description": "Search text too short or too long"},
               503: {"description": "Search disabled or OpenSearch unreachable"}},
)
def search(
    response: Response,
    q: str = Query(..., max_length=200, description="Text to find (2–100 characters)"),
    type: list[Literal["ticket", "report", "asset"]] = Query(default=[]),
    status: list[str] = Query(default=[]),
    client_id: UUID | None = None,
    site_id: UUID | None = None,
    page: int = Query(1, ge=1, le=500),
    page_size: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """ST-176: full-text search across tickets, reports and assets.

    Every logged-in user may call it; results only include record types the
    user's permissions allow and only their own customers/sites.
    """
    response.headers["Cache-Control"] = "private, no-store"
    service = SearchService(db, user, get_search_client())
    return service.search(q, type, status, client_id, site_id, page, page_size)
