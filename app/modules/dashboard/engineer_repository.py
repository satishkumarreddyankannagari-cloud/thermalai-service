from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session

from app.modules.assets.models import Asset
from app.modules.inspections.models import Inspection, InspectionReportVersion
from app.modules.sites.models import Site
from app.modules.tickets.models import Ticket, TicketSchedule


def _assigned_to(engineer_id: UUID):
    mine = Ticket.assigned_site_engineer_id == engineer_id
    return mine, Ticket.is_deleted.is_(False)


class EngineerDashboardRepository:
        @staticmethod
        def count_tickets_by_status(
            db: Session, engineer_id: UUID, statuses: tuple[str, ...]
        ) -> dict[str, int]:
            rows = db.execute(
                select(Ticket.status, func.count())
                .where(*_assigned_to(engineer_id), Ticket.status.in_(statuses))
                .group_by(Ticket.status)
            ).all()
            return {status: count for status, count in rows}  # NOSONAR

        @staticmethod
        def count_visits(
            db: Session, engineer_id: UUID,
            day: tuple[datetime, datetime], week: tuple[datetime, datetime],
        ) -> tuple[int, int]:
            at = TicketSchedule.scheduled_at
            today, this_week = db.execute(
                select(
                    func.coalesce(
                        func.sum(case((and_(at >= day[0], at < day[1]), 1), else_=0)), 0
                    ),
                    func.count(),
                )
                .select_from(TicketSchedule)
                .join(Ticket, Ticket.id == TicketSchedule.ticket_id)
                .where(*_assigned_to(engineer_id), TicketSchedule.is_deleted.is_(False),
                    at >= week[0], at < week[1])
            ).one()
            return int(today), this_week

        @staticmethod
        def pending_uploads(
            db: Session, engineer_id: UUID, limit: int
        ) -> tuple[int, list[Row]]:
            is_pending = Inspection.status == "PENDING"
            is_recapture = (
                Inspection.report_details["rejection_type"].as_string() == "recapture"
            )
            inspection_count = func.count(Inspection.id)
            pending_count = func.sum(case((is_pending, 1), else_=0))
            grouped = (
                select(
                    Ticket.id.label("ticket_id"),
                    Ticket.ticket_number,
                    Ticket.title.label("ticket_title"),
                    Site.name.label("site_name"),
                    inspection_count.label("inspection_count"),
                    pending_count.label("waiting"),
                    func.max(
                        case((and_(is_pending, is_recapture), 1), else_=0)
                    ).label("is_recapture"),
                )
                .outerjoin(Site, Site.id == Ticket.site_id)
                # Deleted inspections stay in the ON clause so empty tickets keep a row.
                .outerjoin(
                    Inspection,
                    and_(
                        Inspection.ticket_id == Ticket.id,
                        Inspection.is_deleted.is_(False),
                    ),
                )
                .where(*_assigned_to(engineer_id), Ticket.status == "SITE_VISITED")
                .group_by(
                    Ticket.id, Ticket.ticket_number, Ticket.title, Site.name,
                    Ticket.site_visited_at,
                )
                .having(or_(inspection_count == 0, pending_count > 0))
            )
            count = select(func.count()).select_from(grouped.subquery())
            total = db.scalar(count)
            query = grouped.order_by(Ticket.site_visited_at).limit(limit)
            rows = db.execute(query).all()
            return total or 0, list(rows)

        @staticmethod
        def awaiting_rework(
            db: Session, engineer_id: UUID, limit: int
        ) -> tuple[int, list[Row]]:
        # JSON keys only: loading all of report_details overflows MySQL's
        # sort buffer.
            rejected_at = Inspection.report_details["rejected_at"].as_string()
            rework = (
                select(
                    Inspection.id.label("inspection_id"),
                    Inspection.inspection_number,
                    Ticket.id.label("ticket_id"),
                    Ticket.ticket_number,
                    Site.name.label("site_name"),
                    Asset.name.label("asset_name"),
                    Inspection.report_details["rejection_remarks"]
                    .as_string()
                    .label("rejection_remarks"),
                    rejected_at.label("rejected_at"),
                )
                .join(Ticket, Ticket.id == Inspection.ticket_id)
                .outerjoin(Site, Site.id == Ticket.site_id)
                .outerjoin(Asset, Asset.id == Inspection.asset_id)
                .where(*_assigned_to(engineer_id), Inspection.is_deleted.is_(False),
                    Inspection.status == "DRAFT", rejected_at.is_not(None))
            )
            total = db.scalar(select(func.count()).select_from(rework.subquery()))
            rows = db.execute(rework.order_by(rejected_at).limit(limit)).all()
            return total or 0, list(rows)

        @staticmethod
        def first_pass_counts(db: Session, engineer_id: UUID) -> tuple[int, int]:
            version = InspectionReportVersion
            first_review = (
                select(
                    version.created_by,
                    version.version_status,
                    func.row_number().over(
                        partition_by=version.inspection_id,
                        order_by=(version.reviewed_at, version.version_number),
                    ).label("review_rank"),
                )
                .join(Inspection, Inspection.id == version.inspection_id)
                .join(Ticket, Ticket.id == Inspection.ticket_id)
                .where(version.reviewed_at.is_not(None),
                    Inspection.is_deleted.is_(False), Ticket.is_deleted.is_(False))
                .subquery()
            )
            is_approved = first_review.c.version_status == "APPROVED"
            approved, reviewed = db.execute(
                select(
                    func.coalesce(func.sum(case((is_approved, 1), else_=0)), 0),
                    func.count(),
                )
                .select_from(first_review)
                .where(
                    first_review.c.review_rank == 1,
                    first_review.c.created_by == engineer_id,
                )
            ).one()
            return int(approved), reviewed

        @staticmethod
        def ticket_queue(
            db: Session, engineer_id: UUID, offset: int, limit: int
        ) -> tuple[int, list[Row]]:
            mine = _assigned_to(engineer_id)
            total = db.scalar(select(func.count()).select_from(Ticket).where(*mine))
            rows = db.execute(
                select(
                    Ticket.id, Ticket.ticket_number, Ticket.title,
                    Site.name.label("site_name"), Ticket.status,
                )
                .outerjoin(Site, Site.id == Ticket.site_id)
                .where(*mine)
                .order_by(Ticket.created_at.desc())
                .offset(offset)
                .limit(limit)
            ).all()
            return total or 0, list(rows)
