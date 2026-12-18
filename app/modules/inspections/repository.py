from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, defer

from app.modules.assets.models import Asset
from app.modules.files.models import FileMaster
from app.modules.inspections.models import Inspection
from app.modules.tickets.models import Ticket, TicketAsset


class InspectionRepository:

    def __init__(self, db: Session):
        self.db = db

    # Ready for Inspection shows Site Visited tickets.
    # A report saved as draft, or rejected back to draft, is still Site Visited.
    # "Site Visited", REPORT_DRAFTED and "Report Rejected" match after normalisation.
    _INSPECTION_TICKET_STATUSES = [
        "SITE_VISITED",
        "REPORT_DRAFTED",
        "IMAGES_UPLOADED",
        "REPORT_REJECTED",
    ]

    # One submitted array must not hide the ticket while other arrays
    # are still waiting for upload, analysis, or QC.
    _OPEN_INSPECTION_STATUSES = [
        "PENDING",
        "IN_PROGRESS",
        "IMAGE_UPLOADED",
        "ANALYSIS_COMPLETED",
        "ANALYSIS_COMPLETE",
        "DRAFT",
    ]
    _TICKET_STATUSES_WITH_REMAINING_WORK = [
        "SITE_VISITED",
        "REPORT_DRAFTED",
        "REPORT_REJECTED",
    ]

    def get_inspection_tickets(self) -> list[Ticket]:
        """
        Returns tickets in Site Visited. Scheduled visits stay on the schedule
        until the visit is marked Site Visited.
        """
        normalised = func.upper(func.replace(Ticket.status, " ", "_"))
        inspection_status = func.upper(func.replace(Inspection.status, " ", "_"))
        conditions = [normalised == s for s in self._INSPECTION_TICKET_STATUSES]
        remaining_work = (
            select(Inspection.id)
            .where(
                Inspection.ticket_id == Ticket.id,
                Inspection.is_deleted.is_(False),
                inspection_status.in_(self._OPEN_INSPECTION_STATUSES),
            )
            .exists()
        )
        stmt = (
            select(Ticket)
            .where(
                Ticket.is_deleted.is_(False),
                or_(
                    or_(*conditions),
                    (
                        normalised.in_(self._TICKET_STATUSES_WITH_REMAINING_WORK)
                        & remaining_work
                    ),
                ),
            )
            .order_by(func.coalesce(Ticket.updated_at, Ticket.created_at).desc())
        )
        return list(self.db.scalars(stmt).all())

    # Keep the old name as an alias so nothing else breaks
    def get_site_visited_tickets(self) -> list[Ticket]:
        return self.get_inspection_tickets()

    def get_assets_for_ticket(self, ticket_id: UUID) -> list[Asset]:
        stmt = (
            select(Asset)
            .join(TicketAsset, TicketAsset.asset_id == Asset.id)
            .where(
                TicketAsset.ticket_id == ticket_id,
                TicketAsset.is_deleted.is_(False),
                Asset.is_deleted.is_(False),
            )
        )
        return list(self.db.scalars(stmt).all())

    # Inspection CRUD

    def create(self, inspection: Inspection) -> Inspection:
        self.db.add(inspection)
        self.db.flush()
        return inspection

    def get_by_id(
        self,
        inspection_id: UUID,
        *,
        for_update: bool = False,
    ) -> Inspection | None:
        statement = select(Inspection).where(
            Inspection.id == inspection_id,
            Inspection.is_deleted.is_(False),
        )

        if for_update:
            statement = (
                statement
                .with_for_update()
                .execution_options(populate_existing=True)
            )

        return self.db.scalar(statement)

    def get_by_ticket_id(self, ticket_id: UUID) -> list[Inspection]:
        """
        Load inspections for a ticket ordered by creation time.
        report_details is deferred (loaded lazily) so that the ORDER BY
        does not force MySQL to sort the full JSON payload in memory,
        which causes an OOM sort error on large AI-result blobs.
        """
        return list(
            self.db.scalars(
                select(Inspection)
                .options(defer(Inspection.report_details))
                .where(
                    Inspection.ticket_id == ticket_id,
                    Inspection.is_deleted.is_(False),
                )
                .order_by(Inspection.created_at.asc())
            ).all()
        )

    def get_by_ticket_asset_application(
        self,
        ticket_id: UUID,
        asset_id: UUID,
        application_type: str,
    ) -> Inspection | None:
        return self.db.scalar(
            select(Inspection).where(
                Inspection.ticket_id == ticket_id,
                Inspection.asset_id == asset_id,
                Inspection.application_type == application_type,
                Inspection.is_deleted.is_(False),
            )
        )

    def update(self, inspection: Inspection) -> Inspection:
        self.db.flush()
        return inspection

    # Images (file_master)

    def get_images_for_inspection(
        self, inspection_id: UUID, *, for_update: bool = False,
    ) -> list[FileMaster]:
        statement = select(FileMaster).where(
            FileMaster.parent_type == "inspections",
            FileMaster.parent_id == inspection_id,
            FileMaster.is_deleted.is_(False),
        ).order_by(FileMaster.created_at.asc())
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return list(self.db.scalars(statement).all())
