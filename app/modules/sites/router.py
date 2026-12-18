from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.sites.schemas import (
    GlobalClientSitesResponse,
    SiteCreate,
    SiteResponse,
    SiteUpdate,
    DeleteSiteResponse,
    SiteOptionResponse,
)
from app.modules.sites.service import SiteService
from app.modules.users.models import User


# ============================================================
# Client-specific Sites router
# ============================================================

router = APIRouter(
    prefix="/api/clients/{client_id}/sites",
    tags=["Sites"],
)


@router.post(
    "",
    response_model=SiteResponse,
    status_code=201,
)
def create_site(
    client_id: UUID,
    payload: SiteCreate,
    request: Request,
    current_user: User = Depends(
        require_permission("SITES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return SiteService(db).create_site(
        client_id=client_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.get(
    "",
    response_model=list[SiteResponse],
)
def list_sites(
    client_id: UUID,
    current_user: User = Depends(
        require_permission("SITES_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return SiteService(db).list_sites(
        client_id=client_id,
        current_user=current_user,
    )


@router.get(
    "/search",
    response_model=list[SiteResponse],
)
def search_sites(
    client_id: UUID,
    search: str = Query(..., min_length=1),
    current_user: User = Depends(
        require_permission("SITES_SEARCH_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return SiteService(db).search_sites(
        client_id=client_id,
        current_user=current_user,
        search=search,
    )


@router.get(
    "/{site_id}",
    response_model=SiteResponse,
)
def get_site(
    client_id: UUID,
    site_id: UUID,
    current_user: User = Depends(
        require_permission("SITES_DETAILS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return SiteService(db).get_site(
        client_id=client_id,
        site_id=site_id,
        current_user=current_user,
    )


@router.put(
    "/{site_id}",
    response_model=SiteResponse,
)
def update_site(
    client_id: UUID,
    site_id: UUID,
    payload: SiteUpdate,
    request: Request,
    current_user: User = Depends(
        require_permission("SITES_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return SiteService(db).update_site(
        client_id=client_id,
        site_id=site_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.delete(
    "/{site_id}",
    response_model=DeleteSiteResponse,
    status_code=200,
)
def delete_site(
    client_id: UUID,
    site_id: UUID,
    request: Request,
    current_user: User = Depends(
        require_permission("SITES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    SiteService(db).delete_site(
        client_id=client_id,
        site_id=site_id,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )

    return DeleteSiteResponse(
        message="Site deleted successfully"
    )

# ============================================================
# Global Sites router
# ============================================================

global_router = APIRouter(
    prefix="/api/sites",
    tags=["Sites"],
)


@global_router.get(
    "",
    response_model=list[GlobalClientSitesResponse],
)
def list_all_sites(
    current_user: User = Depends(
        require_permission("SITES_LIST_VIEW_2")
    ),
    db: Session = Depends(get_db),
):
    return SiteService(db).list_all_sites(
        current_user=current_user,
    )

@global_router.get(
    "/options",
    response_model=list[SiteOptionResponse],
)
def list_site_options(
    client_id: UUID | None = Query(default=None),
    current_user: User = Depends(
        require_permission("SITE_OPTIONS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return SiteService(db).list_site_options(
        current_user=current_user,
        client_id=client_id,
    )


@global_router.get(
    "/search",
    response_model=list[GlobalClientSitesResponse],
)
def search_all_sites(
    search: str = Query(..., min_length=1),
    current_user: User = Depends(
        require_permission("SITES_SEARCH_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return SiteService(db).search_all_sites(
        current_user=current_user,
        search=search,
    )