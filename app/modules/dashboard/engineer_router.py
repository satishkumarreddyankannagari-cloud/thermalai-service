from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.common.utils import validate_timezone
from app.core.access import has_permission
from app.core.database import get_db
from app.core.dependencies import get_current_user, require_permission
from app.modules.tickets.schemas import TicketScheduleResponse
from app.modules.tickets.service import TicketService
from app.modules.users.models import User

from .engineer_service import EngineerDashboardService, local_bounds
from .schemas import EngineerQueuePage, EngineerSummary

router = APIRouter(prefix='/api/dashboard/engineer', tags=['Engineer Dashboard'])

MAX_CALENDAR_DAYS = 42  # a 6-week month grid

def _checked_tz(tz: str) -> str:
    try:
        return validate_timezone(tz)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

@router.get('/summary', response_model=EngineerSummary)
def summary(
    response: Response,
    tz: str = Query(..., max_length=64),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    response.headers['Cache-Control'] = 'private, no-store'
    # Each part checks its own permission in the service; neither = no access at all.
    if not (has_permission(db, user, 'MY_TICKETS_VIEW')
            or has_permission(db, user, 'TICKETS_SCHEDULE_VIEW')):
        raise HTTPException(403, 'Engineer dashboard access not permitted')
    return EngineerDashboardService(db, user).summary(_checked_tz(tz))

@router.get('/calendar', response_model=list[TicketScheduleResponse])
def calendar(
    response: Response,
    from_: date = Query(..., alias='from'),
    to: date = Query(...),
    tz: str = Query(..., max_length=64),
    user: User = Depends(require_permission('TICKETS_SCHEDULE_VIEW')),
    db: Session = Depends(get_db),
):
    response.headers['Cache-Control'] = 'private, no-store'
    if to < from_:
        raise HTTPException(422, "'to' must be on or after 'from'")
    if (to - from_).days + 1 > MAX_CALENDAR_DAYS:
        raise HTTPException(422, f'Range must be {MAX_CALENDAR_DAYS} days or fewer')
    start, end = local_bounds(_checked_tz(tz), from_, to)
    return TicketService(db).get_site_engineer_schedules(user, start, end)


@router.get('/tickets', response_model=EngineerQueuePage)
def tickets(
    response: Response,
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(10, ge=1, le=100),
    user: User = Depends(require_permission('MY_TICKETS_VIEW')),
    db: Session = Depends(get_db),
):
    response.headers['Cache-Control'] = 'private, no-store'
    return EngineerDashboardService(db, user).queue(page, page_size)
