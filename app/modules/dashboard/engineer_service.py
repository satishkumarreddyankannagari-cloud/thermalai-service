from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.access import has_permission
from app.modules.users.models import User

from .engineer_repository import EngineerDashboardRepository as repo
from .schemas import (
    EngineerFirstPass,
    EngineerQueueItem,
    EngineerQueuePage,
    EngineerReworkItem,
    EngineerReworkList,
    EngineerSummary,
    EngineerTicketCounts,
    EngineerUploadItem,
    EngineerUploadList,
    EngineerVisitCounts,
)

LIST_LIMIT = 5
# Order matters: unpacked as (awaiting, accepted, closed).
COUNTED_STATUSES = ("ASSIGNED_TO_SITE_ENGINEER", "SITE_ENGINEER_ACCEPTED", "CLOSED")


def local_bounds(
    tz: str, start_date: date, end_date: date
) -> tuple[datetime, datetime]:
    """Local dates [start_date, end_date] in tz -> naive UTC [start, end).

    scheduled_at is stored as naive UTC, so the bounds are converted to match.
    """
    zone = ZoneInfo(tz)

    def utc_midnight(day: date) -> datetime:
        local = datetime.combine(day, time.min, tzinfo=zone)
        return local.astimezone(UTC).replace(tzinfo=None)

    return utc_midnight(start_date), utc_midnight(end_date + timedelta(days=1))


class EngineerDashboardService:
    def __init__(self, db: Session, user: User):
        self.db = db
        self.user = user

    # ---- summary ----

    def summary(self, tz: str) -> EngineerSummary:
        work = visits = None
        if has_permission(self.db, self.user, "MY_TICKETS_VIEW"):
            work = self._work()
        if has_permission(self.db, self.user, "TICKETS_SCHEDULE_VIEW"):
            visits = self._visits(tz)
        return EngineerSummary(work=work, visits=visits)

    def _work(self) -> EngineerTicketCounts:
        me = self.user.id
        counts = repo.count_tickets_by_status(self.db, me, COUNTED_STATUSES)
        awaiting, accepted, closed = (
            counts.get(status, 0) for status in COUNTED_STATUSES
        )
        uploads_total, upload_rows = repo.pending_uploads(self.db, me, LIST_LIMIT)
        rework_total, rework_rows = repo.awaiting_rework(self.db, me, LIST_LIMIT)
        approved, reviewed = repo.first_pass_counts(self.db, me)
        return EngineerTicketCounts(
            awaiting_acceptance=awaiting, accepted=accepted, closed=closed,
            pending_uploads=EngineerUploadList(total=uploads_total, items=[
                EngineerUploadItem(
                    ticket_id=row.ticket_id, ticket_number=row.ticket_number,
                    ticket_title=row.ticket_title, site_name=row.site_name,
                    # None = no inspections yet ("Not started").
                    waiting=int(row.waiting) if row.inspection_count else None,
                    is_recapture=bool(row.is_recapture),
                )
                for row in upload_rows
            ]),
            awaiting_rework=EngineerReworkList(
                total=rework_total,
                items=[EngineerReworkItem(**row._mapping) for row in rework_rows],
            ),
            first_pass=EngineerFirstPass(
                approved=approved, reviewed=reviewed,
                rate=approved / reviewed if reviewed else None,
            ),
        )

    def _visits(self, tz: str) -> EngineerVisitCounts:
        today = datetime.now(ZoneInfo(tz)).date()
        monday = today - timedelta(days=today.weekday())
        today_count, week_count = repo.count_visits(
            self.db, self.user.id,
            day=local_bounds(tz, today, today),
            week=local_bounds(tz, monday, monday + timedelta(days=6)),
        )
        return EngineerVisitCounts(today=today_count, this_week=week_count)

    # ---- ticket queue ----

    def queue(self, page: int, page_size: int) -> EngineerQueuePage:
        total, rows = repo.ticket_queue(
            self.db, self.user.id, offset=(page - 1) * page_size, limit=page_size
        )
        return EngineerQueuePage(
            items=[EngineerQueueItem(**row._mapping) for row in rows],
            total=total, page=page, page_size=page_size,
        )
