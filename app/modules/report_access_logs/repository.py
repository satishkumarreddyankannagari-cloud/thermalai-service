
from datetime import datetime
from uuid import UUID
from sqlalchemy.orm import Session
from sqlalchemy import and_, false, func, or_, select
from app.modules.report_access_logs.models import ReportAccessLog
from app.modules.tickets.models import Ticket
from app.modules.inspections.models import Inspection
from app.modules.assets.models import Asset
from app.modules.users.models import User
from app.modules.roles.models import Role


class ReportAccessLogRepository:

    def __init__(self, db: Session):
        self.db = db

    def create(self, log: ReportAccessLog):
        self.db.add(log)
        self.db.flush()
        return log

    def get_all(
        self,
        visible_sites: dict[UUID, set[UUID]] | None = None,
        offset: int = 0,
        limit: int = 20,
        ticket_id: UUID | None = None,
        inspection_id: UUID | None = None,
        user_id: UUID | None = None,
        action: str | None = None,
        version_number: int | None = None,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        search: str | None = None,
    ):

        statement = (
            select(
                ReportAccessLog,
                Ticket.ticket_number,
                Ticket.title,
                Inspection.inspection_number,
                Asset.name,
                User.first_name,
                User.last_name,
                User.email,
                Role.name,
            )
            .join(Ticket, Ticket.id == ReportAccessLog.ticket_id)
            .join(
                Inspection,
                Inspection.id == ReportAccessLog.inspection_id,
            )
            .join(Asset, Asset.id == Inspection.asset_id)
            .join(User, User.id == ReportAccessLog.user_id)
            .join(Role, Role.id == User.role_id)
        )
        # Apply tenant and site restrictions before filtering,
        # counting and pagination.
        if visible_sites is not None:
            scope_conditions = [
                and_(
                    Ticket.client_id == client_id,
                    Ticket.site_id.in_(site_ids),
                )
                for client_id, site_ids in visible_sites.items()
                if site_ids
            ]

            statement = statement.where(
                or_(*scope_conditions)
                if scope_conditions
                else false()
            )

        filters = []

        if ticket_id:
            filters.append(ReportAccessLog.ticket_id == ticket_id)

        if inspection_id:
            filters.append(
                ReportAccessLog.inspection_id == inspection_id
            )

        if user_id:
            filters.append(ReportAccessLog.user_id == user_id)

        if action:
            filters.append(
                ReportAccessLog.action == action.upper()
            )

        if version_number is not None:
            filters.append(
                ReportAccessLog.version_number == version_number
            )

        if start_date:
            filters.append(
                ReportAccessLog.accessed_at >= start_date
            )

        if end_date:
            filters.append(
                ReportAccessLog.accessed_at <= end_date
            )

        if search:
            pattern = f"%{search}%"

            filters.append(
                Ticket.ticket_number.ilike(pattern)
                | Ticket.title.ilike(pattern)
                | Inspection.inspection_number.ilike(pattern)
                | Asset.name.ilike(pattern)
                | User.email.ilike(pattern)
                | ReportAccessLog.user_name.ilike(pattern)
            )

        if filters:
            statement = statement.where(*filters)

        # Apply all filters once, then calculate counts.
        filtered = statement.order_by(None).subquery()

        total = self.db.scalar(
            select(func.count()).select_from(filtered)
        ) or 0

        views = self.db.scalar(
            select(func.count())
            .select_from(filtered)
            .where(filtered.c.action == "VIEW")
        ) or 0

        downloads = self.db.scalar(
            select(func.count())
            .select_from(filtered)
            .where(filtered.c.action == "DOWNLOAD")
        ) or 0

        previews = self.db.scalar(
            select(func.count())
            .select_from(filtered)
            .where(filtered.c.action == "PREVIEW")
        ) or 0

        rows = self.db.execute(
            statement
            .order_by(ReportAccessLog.accessed_at.desc())
            .offset(offset)
            .limit(limit)
        ).all()

        return rows, total, views, previews, downloads
