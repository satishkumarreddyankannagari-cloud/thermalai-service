
from datetime import datetime, timedelta, timezone
from uuid import UUID
from app.core.access import (
    allowed_client_ids,
    allowed_site_ids,
    is_root_admin,
)
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.report_access_logs.models import ReportAccessLog
from app.modules.report_access_logs.repository import (
    ReportAccessLogRepository,
)
from app.modules.inspections.models import Inspection, InspectionReportVersion
from app.modules.tickets.models import Ticket
from app.modules.users.models import User
from app.modules.roles.models import Role


class ReportAccessLogService:

    _IST = timezone(timedelta(hours=5, minutes=30), name="IST")

    @classmethod
    def _to_ist(cls, value: datetime | None) -> datetime | None:
        """Convert a stored UTC timestamp to an explicitly offset IST value.

        Report access timestamps are stored as naive UTC in MySQL. Keep that
        storage convention unchanged, and attach UTC before converting so the
        API serializes the correct +05:30 offset.
        """
        if value is None:
            return None

        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)

        return value.astimezone(cls._IST)

    def __init__(self, db: Session):
        self.db = db
        self.repository = ReportAccessLogRepository(db)

    def record_access(
        self,
        inspection: Inspection,
        current_user: User,
        action: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> ReportAccessLog:

        action = action.upper()

        if action not in ("VIEW", "PREVIEW", "DOWNLOAD"):
            raise HTTPException(
                status_code=400,
                detail="Invalid report access action. Allowed: VIEW, PREVIEW, DOWNLOAD.",
            )

        if inspection.status != "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="Only approved reports can be audited as released reports.",
            )

        ticket = self.db.get(Ticket, inspection.ticket_id)

        if not ticket or ticket.is_deleted:
            raise HTTPException(
                status_code=404,
                detail="Associated ticket not found.",
            )

        role = self.db.get(Role, current_user.role_id)

        # The access event must point to the exact approved report snapshot,
        # not merely to the inspection's mutable report_details JSON.
        approved_version = self.db.scalar(
            select(InspectionReportVersion)
            .where(
                InspectionReportVersion.inspection_id == inspection.id,
                InspectionReportVersion.version_status == "APPROVED",
            )
            .order_by(
                InspectionReportVersion.reviewed_at.desc(),
                InspectionReportVersion.version_number.desc(),
            )
            .limit(1)
        )

        log = ReportAccessLog(
            ticket_id=inspection.ticket_id,
            inspection_id=inspection.id,

            report_version_id=approved_version.id if approved_version else None,
            version_number=approved_version.version_number if approved_version else None,

            report_status=inspection.status,

            user_id=current_user.id,
            user_name=current_user.name,
            user_email=current_user.email,
            user_role=role.name if role else "UNKNOWN",

            action=action,
            accessed_at=datetime.now(timezone.utc).replace(
                tzinfo=None
            ),

            ip_address=ip_address,
            user_agent=user_agent,
        )

        return self.repository.create(log)

    def get_access_logs(
        self,
        current_user: User,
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

        if action and action.upper() not in ("VIEW", "PREVIEW", "DOWNLOAD"):
            raise HTTPException(
                status_code=400,
                detail="Action must be VIEW, PREVIEW or DOWNLOAD.",
            )

        if start_date and end_date and start_date > end_date:
            raise HTTPException(
                status_code=400,
                detail="Start date cannot be after end date.",
            )
        
        # Root ADMIN retains platform-wide report-log visibility.
        # Every other user is limited to assigned client/site scopes.

        visible_sites = None

        if not is_root_admin(self.db, current_user):
            visible_sites = {
                client_id: allowed_site_ids(
                    self.db,
                    current_user,
                    client_id,
                )
                for client_id in allowed_client_ids(
                    self.db,
                    current_user,
                )
            }
        rows, total, views, previews, downloads = self.repository.get_all(
            visible_sites=visible_sites,
            offset=offset,
            limit=limit,
            ticket_id=ticket_id,
            inspection_id=inspection_id,
            user_id=user_id,
            action=action,
            version_number=version_number,
            start_date=start_date,
            end_date=end_date,
            search=search,
        )

        items = []

        for row in rows:
            (
                log,
                ticket_number,
                ticket_title,
                inspection_number,
                asset_name,
                first_name,
                last_name,
                email,
                role_name,
            ) = row

            items.append({
                "id": log.id,

                "ticket_id": log.ticket_id,
                "ticket_number": ticket_number,
                "ticket_title": ticket_title,

                "inspection_id": log.inspection_id,
                "inspection_number": inspection_number,
                "asset_name": asset_name,

                "report_version_id": log.report_version_id,
                "version_number": log.version_number,
                "report_status": log.report_status,

                "user_id": log.user_id,
                "user_name": log.user_name,
                "user_email": log.user_email,
                "user_role": log.user_role,

                "action": log.action,
                "accessed_at": self._to_ist(log.accessed_at),

                "ip_address": log.ip_address,
                "user_agent": log.user_agent,
            })

        return {
            "total": total,
            "views": views,
            "previews": previews,
            "downloads": downloads,
            "offset": offset,
            "limit": limit,
            "items": items,
        }