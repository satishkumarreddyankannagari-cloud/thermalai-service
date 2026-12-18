from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.replacement_cameras.models import ReplacementCameraRequest


class ReplacementCameraRequestRepository:
    @staticmethod
    def create(db: Session, request: ReplacementCameraRequest) -> ReplacementCameraRequest:
        db.add(request)
        db.flush()
        return request

    @staticmethod
    def get_by_id(
        db: Session, request_id: UUID, *, for_update: bool = False
    ) -> ReplacementCameraRequest | None:
        stmt = select(ReplacementCameraRequest).where(
            ReplacementCameraRequest.id == request_id
        )
        if for_update:
            stmt = stmt.with_for_update()
        return db.scalar(stmt)

    @staticmethod
    def list_for_ticket(db: Session, ticket_id: UUID) -> list[ReplacementCameraRequest]:
        stmt = (
            select(ReplacementCameraRequest)
            .where(ReplacementCameraRequest.ticket_id == ticket_id)
            .order_by(ReplacementCameraRequest.submitted_at.desc())
        )
        return list(db.scalars(stmt).all())

    @staticmethod
    def list_all(
        db: Session, status: str | None = None
    ) -> list[ReplacementCameraRequest]:
        stmt = select(ReplacementCameraRequest)
        if status:
            stmt = stmt.where(ReplacementCameraRequest.status == status.upper())
        stmt = stmt.order_by(ReplacementCameraRequest.submitted_at.desc())
        return list(db.scalars(stmt).all())

    @staticmethod
    def get_pending_for_ticket(
        db: Session, ticket_id: UUID
    ) -> ReplacementCameraRequest | None:
        stmt = (
            select(ReplacementCameraRequest)
            .where(
                ReplacementCameraRequest.ticket_id == ticket_id,
                ReplacementCameraRequest.status == "PENDING_APPROVAL",
            )
            .with_for_update()
        )
        return db.scalar(stmt)

    @staticmethod
    def get_latest_for_ticket(
        db: Session, ticket_id: UUID
    ) -> ReplacementCameraRequest | None:
        stmt = (
            select(ReplacementCameraRequest)
            .where(ReplacementCameraRequest.ticket_id == ticket_id)
            .order_by(ReplacementCameraRequest.submitted_at.desc())
            .limit(1)
        )
        return db.scalar(stmt)
