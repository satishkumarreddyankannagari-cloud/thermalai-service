from uuid import UUID
from sqlalchemy import cast, func, or_, select,and_
from sqlalchemy.dialects.mysql import INTEGER as MysqlINTEGER
from sqlalchemy.orm import Session
from datetime import datetime
from app.modules.roles.models import Role
from app.modules.tickets.models import (
    ReportAcknowledgement,
    Ticket,
    TicketAsset,
    TicketSchedule,
    TicketHistory,
)
from app.modules.configuration.models import TicketStatus
from app.modules.users.models import User
from app.modules.files.models import FileMaster
from app.common.file_constants import FileParentType, FilePurpose
from app.modules.tickets.models import TicketExceptionRequest
class TicketRepository:

    @staticmethod
    def get_acknowledgement(
        db: Session,
        ticket_id: UUID,
    ) -> ReportAcknowledgement | None:
        return db.scalar(
            select(ReportAcknowledgement).where(
                ReportAcknowledgement.ticket_id == ticket_id
            )
        )

    # =========================================================
    # CREATE TICKET
    # =========================================================

    @staticmethod
    def create(
        db: Session,
        ticket: Ticket,
    ) -> Ticket:
        db.add(ticket)
        db.flush()          # ✅ no refresh
        return ticket

    @staticmethod
    def get_by_id(
        db: Session,
        ticket_id: UUID,
    ) -> Ticket | None:
        statement = (
            select(Ticket)
            .where(
                Ticket.id == ticket_id,
                Ticket.is_deleted.is_(False),
            )
        )
        return db.scalar(statement)

    @staticmethod
    def get_all(db: Session) -> list[Ticket]:
        statement = (
            select(Ticket)
            .where(Ticket.is_deleted.is_(False))
            .order_by(Ticket.created_at.desc())
        )
        return list(db.scalars(statement).all())

    @staticmethod
    def get_by_customer(
        db: Session,
        customer_user_id: UUID,
    ) -> list[Ticket]:
        statement = (
            select(Ticket)
            .where(
                Ticket.customer_user_id == customer_user_id,
                Ticket.is_deleted.is_(False),
            )
            .order_by(Ticket.created_at.desc())
        )
        return list(db.scalars(statement).all())

    @staticmethod
    def get_by_site_engineer(
        db: Session,
        site_engineer_id: UUID,
    ) -> list[Ticket]:
        statement = (
            select(Ticket)
            .where(
                Ticket.assigned_site_engineer_id == site_engineer_id,
                Ticket.is_deleted.is_(False),
            )
            .order_by(Ticket.created_at.desc())
        )
        return list(db.scalars(statement).all())

    
    @staticmethod
    def list_paginated(
        db: Session,
        *,
        customer_user_id: UUID | None = None,
        site_engineer_id: UUID | None = None,
        client_id: UUID | None = None,
        status: str | None = None,
        search: str | None = None,
        offset: int = 0,
        limit: int = 20,
        accessible_scopes: set[tuple[UUID, UUID]] | None,
    ) -> tuple[list[Ticket], int]:

        filters = [Ticket.is_deleted.is_(False)]

        # The personal queue uses engineer assignment as its access scope.
        if accessible_scopes is None:
            if site_engineer_id is None:
                return [], 0
        elif not accessible_scopes:
            return [], 0
        else:
            filters.append(
                or_(
                    *[
                        and_(Ticket.client_id == cid, Ticket.site_id == sid)
                        for cid, sid in accessible_scopes
                    ]
                )
            )

        if customer_user_id is not None:
            filters.append(
                Ticket.customer_user_id == customer_user_id
            )

        if site_engineer_id is not None:
            filters.append(
                Ticket.assigned_site_engineer_id == site_engineer_id
            )

        if client_id is not None:
            filters.append(Ticket.client_id == client_id)

        if status:
            filters.append(Ticket.status == status)

        if search:
            search_pattern = f"%{search}%"
            filters.append(
                or_(
                    Ticket.ticket_number.ilike(search_pattern),
                    Ticket.title.ilike(search_pattern),
                    Ticket.scope_note.ilike(search_pattern),
                    Ticket.priority.ilike(search_pattern),
                    Ticket.status.ilike(search_pattern),
                )
            )

        total = db.scalar(
            select(func.count())
            .select_from(Ticket)
            .where(*filters)
        ) or 0

        statement = (
            select(Ticket)
            .where(*filters)
            .order_by(Ticket.created_at.desc())
            .offset(offset)
            .limit(limit)
        )

        return list(db.scalars(statement).all()), int(total)

    @staticmethod
    def search(
        db: Session,
        search: str,
        customer_user_id: UUID | None = None,
        site_engineer_id: UUID | None = None,
    ) -> list[Ticket]:
        search_pattern = f"%{search}%"
        statement = (
            select(Ticket)
            .where(
                Ticket.is_deleted.is_(False),
                or_(
                    Ticket.ticket_number.ilike(search_pattern),
                    Ticket.title.ilike(search_pattern),
                    Ticket.scope_note.ilike(search_pattern),
                    Ticket.priority.ilike(search_pattern),
                    Ticket.status.ilike(search_pattern),
                ),
            )
        )
        if customer_user_id is not None:
            statement = statement.where(
                Ticket.customer_user_id == customer_user_id
            )
        if site_engineer_id is not None:
            statement = statement.where(
                Ticket.assigned_site_engineer_id == site_engineer_id
            )
        statement = statement.order_by(Ticket.created_at.desc())
        return list(db.scalars(statement).all())

    @staticmethod
    def get_latest_ticket(db: Session) -> Ticket | None:
        # Extract the numeric suffix after any prefix (e.g. "TKT-" or "TKT")
        # and return the ticket with the highest number, regardless of format.
        numeric_part = func.cast(
            func.regexp_replace(Ticket.ticket_number, r"[^0-9]", ""),
            MysqlINTEGER,
        )
        statement = (
            select(Ticket)
            .order_by(numeric_part.desc())
            .limit(1)
        )
        return db.scalar(statement)
    

    # =========================================================
    # TICKET-ASSET MAPPING
    # =========================================================

    @staticmethod
    def create_ticket_asset(
        db: Session,
        ticket_id: UUID,
        asset_id: UUID,
    ) -> TicketAsset:
        ticket_asset = TicketAsset(
            ticket_id=ticket_id,
            asset_id=asset_id,
        )
        db.add(ticket_asset)
        db.flush()          # ✅ no refresh
        return ticket_asset

    @staticmethod
    def get_asset_ids(
        db: Session,
        ticket_id: UUID,
    ) -> list[UUID]:
        statement = (
            select(TicketAsset.asset_id)
            .where(
                TicketAsset.ticket_id == ticket_id,
                TicketAsset.is_deleted.is_(False),
            )
        )
        return list(db.scalars(statement).all())

    @staticmethod
    def delete_ticket_assets(
        db: Session,
        ticket_id: UUID,
    ) -> None:
        statement = (
            select(TicketAsset)
            .where(
                TicketAsset.ticket_id == ticket_id,
                TicketAsset.is_deleted.is_(False),
            )
        )
        for ticket_asset in db.scalars(statement).all():
            db.delete(ticket_asset)
        db.flush()

    @staticmethod
    def get_site_engineer_by_id(
        db: Session,
        site_engineer_id: UUID | None,
    ) -> User | None:
        statement = (
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(
                User.id == site_engineer_id,
                User.is_deleted.is_(False),
                Role.is_deleted.is_(False),
                func.replace(
                    func.upper(Role.name), " ", "_"
                ).in_(("SITE_ENGINEER", "FIELD_ENGINEER")),
            )
        )
        return db.scalar(statement)

    @staticmethod
    def update(
        db: Session,
        ticket: Ticket,
    ) -> Ticket:
        db.flush()          # ✅ no refresh
        return ticket

    @staticmethod
    def get_ticket_summary(db: Session):
        # Fetch terminal status names dynamically from ticket_statuses table
        from app.modules.configuration.models import TicketStatus as TicketStatusModel
        terminal_statuses = db.scalars(
            select(TicketStatusModel.name).where(
                TicketStatusModel.is_terminal.is_(True)
            )
        ).all()

        # Build CASE expression: count tickets whose status is any terminal status
        if terminal_statuses:
            from sqlalchemy import case
            completed_expr = func.sum(
                case(
                    (Ticket.status.in_(terminal_statuses), 1),
                    else_=0,
                )
            ).label("completed_tickets")
        else:
            # Fallback: nothing is completed if no terminal statuses configured
            from sqlalchemy import literal
            completed_expr = func.sum(literal(0)).label("completed_tickets")

        statement = (
            select(
                Ticket.client_id,
                func.count(Ticket.id).label("total_tickets"),
                completed_expr,
            )
            .where(Ticket.is_deleted.is_(False))
            .group_by(Ticket.client_id)
        )
        return db.execute(statement).all()

    @staticmethod
    def get_latest_schedule(db: Session) -> TicketSchedule | None:
        statement = (
            select(TicketSchedule)
            .order_by(TicketSchedule.created_at.desc())
            .limit(1)
        )
        return db.scalar(statement)

    # =========================================================
    # SCHEDULE
    # =========================================================

    @staticmethod
    def create_schedule(
        db: Session,
        schedule: TicketSchedule,
    ) -> TicketSchedule:
        db.add(schedule)
        db.flush()          # ✅ no refresh
        return schedule

    @staticmethod
    def get_schedule_by_ticket_id(
        db: Session,
        ticket_id: UUID,
        include_deleted: bool = False,
    ) -> TicketSchedule | None:
        query = db.query(TicketSchedule).filter(
            TicketSchedule.ticket_id == ticket_id
        )

        if not include_deleted:
            query = query.filter(
                TicketSchedule.is_deleted.is_(False)
            )
        return query.first()

    @staticmethod
    def update_schedule(
        db: Session,
        schedule: TicketSchedule,
    ) -> TicketSchedule:
        db.flush()          # ✅ no refresh
        return schedule

    @staticmethod
    def get_schedules_for_site_engineer(
        db: Session,
        site_engineer_id: UUID,
        start: datetime | None = None,
        end: datetime | None = None,
    ):
        statement = (
            select(TicketSchedule)
            .join(Ticket, Ticket.id == TicketSchedule.ticket_id)
            .where(
                Ticket.assigned_site_engineer_id == site_engineer_id,
                TicketSchedule.is_deleted.is_(False),
                Ticket.is_deleted.is_(False),
            )
        )
        if start is not None and end is not None:
            statement = statement.where(
                TicketSchedule.scheduled_at >= start,
                TicketSchedule.scheduled_at < end,
            ).order_by(TicketSchedule.scheduled_at)

        return list(db.scalars(statement).all())

    @staticmethod
    def get_all_schedules(
        db: Session,
    ) -> list[TicketSchedule]:
        statement = (
            select(TicketSchedule)
            .where(
                TicketSchedule.is_deleted.is_(False)
            )
            .order_by(
                TicketSchedule.scheduled_at.asc()
            )
        )

        return list(
            db.scalars(statement).all()
        )

    @staticmethod
    def get_latest_schedule_number(
        db: Session,
    ) -> str | None:

        statement = (
            select(TicketSchedule.schedule_number)
            .order_by(
                TicketSchedule.schedule_number.desc()
            )
            .limit(1)
        )

        return db.scalar(statement)

    # =========================================================
    # HISTORY
    # =========================================================

    @staticmethod
    def get_history(
        db: Session,
        ticket_id: UUID,
    ) -> list[TicketHistory]:
        statement = (
            select(TicketHistory)
            .where(
                TicketHistory.ticket_id == ticket_id,
                TicketHistory.is_deleted.is_(False),
            )
            .order_by(TicketHistory.changed_at.asc())
        )
        return list(db.scalars(statement).all())

    # =========================================================
    # ATTACHMENTS — stored in file_master
    # =========================================================

    @staticmethod
    def get_attachments_by_ticket_id(
        db: Session,
        ticket_id: UUID,
    ) -> list[FileMaster]:
        statement = (
            select(FileMaster)
            .where(
                FileMaster.parent_type == FileParentType.TICKETS.value,
                FileMaster.parent_id == ticket_id,
                FileMaster.purpose == FilePurpose.ATTACHMENT.value,
                FileMaster.is_deleted.is_(False),
            )
            .order_by(FileMaster.created_at.asc())
        )
        return list(db.scalars(statement).all())

        
    @staticmethod
    def get_attachment_by_id(
        db: Session,
        attachment_id: UUID,
        ticket_id: UUID | None = None,
    ) -> FileMaster | None:
        query = db.query(FileMaster).filter(
            FileMaster.id == attachment_id,
            FileMaster.parent_type == FileParentType.TICKETS.value,
            FileMaster.purpose == FilePurpose.ATTACHMENT.value,
            FileMaster.is_deleted.is_(False),
        )

        if ticket_id is not None:
            query = query.filter(
                FileMaster.parent_id == ticket_id,
            )

        return query.first()


    @staticmethod
    def update_attachment(
        db: Session,
        attachment: FileMaster,
    ) -> FileMaster:
        db.flush()
        return attachment

    @staticmethod
    def soft_delete_attachment(
        db: Session,
        attachment: FileMaster,
        deleted_at: datetime,
        updated_at: datetime,
    ) -> None:
        attachment.is_deleted = True
        attachment.deleted_at = deleted_at
        attachment.updated_at = updated_at

        db.add(attachment)
        db.flush()

    @staticmethod
    def soft_delete_all_attachments(
        db: Session,
        ticket_id: UUID,
        deleted_at,
    ) -> list[str]:
        attachments = TicketRepository.get_attachments_by_ticket_id(
            db,
            ticket_id,
        )

        storage_keys = []

        for attachment in attachments:
            attachment.is_deleted = True
            attachment.deleted_at = deleted_at
            attachment.updated_at = deleted_at
            storage_keys.append(attachment.storage_path)

        db.flush()
        return storage_keys

    @staticmethod
    def soft_delete_related(
        db: Session,
        ticket_id: UUID,
        deleted_at,
    ) -> None:
        """
        Soft-delete all child rows for a ticket:
          - ticket_assets
          - ticket_schedules
          - ticket_status_history
        """
        # ticket_assets
        assets_stmt = (
            select(TicketAsset)
            .where(
                TicketAsset.ticket_id == ticket_id,
                TicketAsset.is_deleted.is_(False),
            )
        )
        for row in db.scalars(assets_stmt).all():
            row.is_deleted = True
            row.deleted_at = deleted_at

        # ticket_schedules
        sched_stmt = (
            select(TicketSchedule)
            .where(
                TicketSchedule.ticket_id == ticket_id,
                TicketSchedule.is_deleted.is_(False),
            )
        )
        for row in db.scalars(sched_stmt).all():
            row.is_deleted = True
            row.deleted_at = deleted_at
            row.updated_at = deleted_at

        # ticket_status_history
        hist_stmt = (
            select(TicketHistory)
            .where(
                TicketHistory.ticket_id == ticket_id,
                TicketHistory.is_deleted.is_(False),
            )
        )
        for row in db.scalars(hist_stmt).all():
            row.is_deleted = True
            row.deleted_at = deleted_at

        db.flush()

    @staticmethod
    def soft_delete_ticket(
        db: Session,
        ticket: Ticket,
        deleted_at,
    ) -> Ticket:
        ticket.is_deleted = True
        ticket.deleted_at = deleted_at
        ticket.updated_at = deleted_at
        db.flush()
        return ticket

    @staticmethod
    def get_engineer_schedule_conflict(
        db: Session,
        site_engineer_id: UUID,
        scheduled_at,
        exclude_ticket_id: UUID | None = None,
    ) -> TicketSchedule | None:

        statement = (
            select(TicketSchedule)
            .join(
                Ticket,
                Ticket.id == TicketSchedule.ticket_id,
            )
            .where(
                Ticket.assigned_site_engineer_id == site_engineer_id,
                TicketSchedule.scheduled_at == scheduled_at,
                TicketSchedule.is_deleted.is_(False),
                Ticket.is_deleted.is_(False),
            )
        )

        if exclude_ticket_id is not None:
            statement = statement.where(
                TicketSchedule.ticket_id != exclude_ticket_id
            )

        return db.scalar(statement)

    @staticmethod
    def get_by_id_for_update(
        db: Session,
        ticket_id: UUID,
    ) -> Ticket | None:
        statement = (
            select(Ticket)
            .where(
                Ticket.id == ticket_id,
                Ticket.is_deleted.is_(False),
            )
            .with_for_update()
        )
        return db.scalar(statement)

    @staticmethod
    def create_exception_request(
        db: Session,
        request: TicketExceptionRequest,
    ) -> TicketExceptionRequest:
        db.add(request)
        db.flush()
        return request

    @staticmethod
    def get_active_exception_request(
        db: Session,
        ticket_id: UUID,
    ) -> TicketExceptionRequest | None:
        statement = (
            select(TicketExceptionRequest)
            .where(
                TicketExceptionRequest.ticket_id == ticket_id,
                TicketExceptionRequest.request_status.in_([
                    "PENDING_ENGINEER_RESPONSE",
                    "CONFLICT_REPORTED",
                ]),
            )
            .order_by(TicketExceptionRequest.requested_at.desc())
            .limit(1)
        )
        return db.scalar(statement)

    @staticmethod
    def get_exception_request_by_id(
        db: Session,
        request_id: UUID,
    ) -> TicketExceptionRequest | None:
        statement = select(TicketExceptionRequest).where(
            TicketExceptionRequest.id == request_id
        )
        return db.scalar(statement)

    @staticmethod
    def update_exception_request(
        db: Session,
        request: TicketExceptionRequest,
    ) -> TicketExceptionRequest:
        db.flush()
        return request

    @staticmethod
    def get_exception_requests(
        db: Session,
        ticket_id: UUID,
    ) -> list[TicketExceptionRequest]:
        statement = (
            select(TicketExceptionRequest)
            .where(TicketExceptionRequest.ticket_id == ticket_id)
            .order_by(TicketExceptionRequest.requested_at.asc())
        )

        return list(db.scalars(statement).all())