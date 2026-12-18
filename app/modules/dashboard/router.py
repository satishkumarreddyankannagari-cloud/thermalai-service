from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Response, HTTPException, Path
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.dependencies import require_admin_family, require_permission
from app.modules.users.models import User
from .schemas import Summary, DetailPage, FindingDetail, SiteRiskSummary
from .service import DashboardService

router = APIRouter(prefix='/api/dashboard', tags=['Administrator Dashboard'], dependencies=[Depends(require_admin_family)])
VIEW = require_permission('DASHBOARD_VIEW')

@router.get('', response_model=Summary)
def summary(response: Response, days: int = Query(30, ge=7, le=90), heatmap_page: int = Query(1,ge=1,le=1000000), user: User = Depends(VIEW), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'private, no-store'
    if days not in (7, 30, 90):
        raise HTTPException(422, 'days must be 7, 30 or 90')
    return DashboardService(db,user).summary(days,heatmap_page)

@router.get('/details', response_model=DetailPage)
def details(response: Response, section: Literal['customers','tickets','approvals','assets','findings','site_findings'], kind: Literal['all','active','closed','other_terminal','overdue'] = 'all', status: str | None = Query(None,max_length=100), client_id: UUID | None = None, page: int = Query(1,ge=1,le=1000000), page_size: int = Query(10,ge=1,le=100),
            site_id: UUID | None = Query(None, description="site_findings only: the site to drill into"),
            severity: str | None = Query(None, max_length=100, description="site_findings only: one severity column"),
            user: User = Depends(VIEW), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'private, no-store'
    return DashboardService(db,user).details(section,kind,status,client_id,page,page_size,site_id,severity)


@router.get('/site-risk', response_model=SiteRiskSummary,
            responses={403: {'description': 'Dashboard findings access not permitted'}})
def site_risk(response: Response,
              page: int = Query(1, ge=1, le=1000000),
              page_size: int = Query(12, ge=1, le=50),
              client_id: UUID | None = Query(None, description="Only this customer's sites"),
              user: User = Depends(VIEW), db: Session = Depends(get_db)):
    """ST-130: open reviewed findings per site × severity, riskiest site first."""
    response.headers['Cache-Control'] = 'private, no-store'
    return DashboardService(db, user).site_risk(page, page_size, client_id)


@router.get('/findings/{inspection_id}/{panel_index}', response_model=FindingDetail,
            responses={403: {'description': 'Dashboard findings access not permitted'},
                       404: {'description': 'Finding unavailable or no longer critical'}})
def finding_detail(response: Response, inspection_id: UUID,
                   panel_index: int = Path(..., ge=0),
                   include_previews: bool = Query(True, description="Include stored raster previews"),
                   scope: Literal['critical', 'open'] = Query('critical', description="'open': any severity (site risk drill-down)"),
                   user: User = Depends(VIEW), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'private, no-store'
    return DashboardService(db, user).finding_detail(inspection_id, panel_index, include_previews=include_previews,
                                                     any_severity=scope == 'open')
