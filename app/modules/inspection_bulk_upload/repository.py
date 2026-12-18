from uuid import UUID
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.modules.users.models import User
from app.modules.inspection_bulk_upload.models import (
    InspectionBulkUploadSession,
    InspectionBulkUploadImage,
)
from app.modules.files.models import FileMaster
from app.modules.inspections.models import Inspection
from app.modules.tickets.models import Ticket


class BulkUploadRepository:

    def __init__(self, db: Session):
        self.db = db

    # ── Sessions ─────────────────────────────────────────────────────────────

    ACTIVE_SESSION_STATUSES = (
        "UPLOADING",
        "PROCESSING",
        "READY_FOR_REVIEW",
    )

    def get_active_bulk_upload_session_for_ticket(
        self,
        ticket_id: UUID,
        *,
        for_update: bool = False,
    ) -> InspectionBulkUploadSession | None:

        stmt = (
            select(InspectionBulkUploadSession)
            .where(
                InspectionBulkUploadSession.ticket_id == ticket_id,
                InspectionBulkUploadSession.is_deleted.is_(False),
                InspectionBulkUploadSession.status.in_(
                    self.ACTIVE_SESSION_STATUSES
                ),
            )
            .order_by(
                InspectionBulkUploadSession.created_at.desc()
            )
            .limit(1)
        )

        if for_update:
            stmt = stmt.with_for_update()

        return self.db.scalar(stmt)


    def get_latest_bulk_upload_session_for_ticket(
        self,
        ticket_id: UUID,
    ) -> InspectionBulkUploadSession | None:

        stmt = (
            select(InspectionBulkUploadSession)
            .where(
                InspectionBulkUploadSession.ticket_id == ticket_id,
                InspectionBulkUploadSession.is_deleted.is_(False),
            )
            .order_by(
                InspectionBulkUploadSession.created_at.desc()
            )
            .limit(1)
        )

        return self.db.scalar(stmt)

    def create_bulk_upload_session(
        self,
        session: InspectionBulkUploadSession,
    ) -> InspectionBulkUploadSession:
        self.db.add(session)
        self.db.flush()
        return session

    create_session = create_bulk_upload_session

    def get_bulk_upload_session(
        self,
        session_id: UUID,
        *,
        for_update: bool = False,
    ) -> InspectionBulkUploadSession | None:
        stmt = select(InspectionBulkUploadSession).where(
            InspectionBulkUploadSession.id == session_id,
            InspectionBulkUploadSession.is_deleted.is_(False),
        )
        if for_update:
            stmt = stmt.with_for_update()

        return self.db.scalar(stmt)

    get_session = get_bulk_upload_session

    def get_bulk_upload_sessions_for_ticket(
        self,
        ticket_id: UUID,
        *,
        include_deleted: bool = False,
    ) -> list[InspectionBulkUploadSession]:
        stmt = (
            select(InspectionBulkUploadSession)
            .where(InspectionBulkUploadSession.ticket_id == ticket_id)
            .order_by(InspectionBulkUploadSession.created_at.desc())
        )
        if not include_deleted:
            stmt = stmt.where(InspectionBulkUploadSession.is_deleted.is_(False))

        return list(self.db.scalars(stmt).all())

    get_sessions_for_ticket = get_bulk_upload_sessions_for_ticket

    def get_bulk_upload_history_page(
        self,
        ticket_id: UUID,
        *,
        uploader_id: UUID | None,
        status: str | None,
        page: int,
        page_size: int,
    ):
        filters = [
            InspectionBulkUploadSession.ticket_id == ticket_id,
            InspectionBulkUploadSession.is_deleted.is_(False),
        ]

        if uploader_id is not None:
            filters.append(
                InspectionBulkUploadSession.uploaded_by == uploader_id
            )

        # Summary covers all visible sessions, independent of the
        # selected status filter and page.
        status_counts = {
            session_status: int(count)
            for session_status, count in self.db.execute(
                select(
                    InspectionBulkUploadSession.status,
                    func.count(InspectionBulkUploadSession.id),
                )
                .where(*filters)
                .group_by(InspectionBulkUploadSession.status)
            ).all()
        }

        page_filters = list(filters)
        if status is not None:
            page_filters.append(
                InspectionBulkUploadSession.status == status
            )

        total = int(
            self.db.scalar(
                select(func.count(InspectionBulkUploadSession.id))
                .where(*page_filters)
            ) or 0
        )

        sessions = list(
            self.db.scalars(
                select(InspectionBulkUploadSession)
                .where(*page_filters)
                .order_by(
                    InspectionBulkUploadSession.created_at.desc(),
                    InspectionBulkUploadSession.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).all()
        )

        return sessions, total, status_counts

    def get_bulk_upload_history_file_counts(
        self,
        session_ids: list[UUID],
    ) -> dict[UUID, int]:
        if not session_ids:
            return {}

        # Deliberately include soft-deleted image metadata.
        # This is "uploaded files", not "currently available files".
        rows = self.db.execute(
            select(
                InspectionBulkUploadImage.upload_session_id,
                func.count(InspectionBulkUploadImage.id),
            )
            .where(
                InspectionBulkUploadImage.upload_session_id.in_(
                    session_ids
                )
            )
            .group_by(InspectionBulkUploadImage.upload_session_id)
        ).all()

        return {
            session_id: int(count)
            for session_id, count in rows
        }

    def get_bulk_upload_history_actor_names(
        self,
        user_ids: set[UUID],
    ) -> dict[UUID, str]:
        if not user_ids:
            return {}

        rows = self.db.execute(
            select(User.id, User.first_name, User.last_name)
            .where(User.id.in_(list(user_ids)))
        ).all()

        return {
            user_id: (
                f"{first_name or ''} {last_name or ''}".strip()
                or "Unknown user"
            )
            for user_id, first_name, last_name in rows
        }

    def get_bulk_upload_history_images(
        self,
        session_id: UUID,
    ):
        # Preserve historical image metadata even when FileMaster
        # is deleted or unavailable. Never use this query for editing.
        return self.db.execute(
            select(InspectionBulkUploadImage, FileMaster)
            .outerjoin(
                FileMaster,
                FileMaster.id == InspectionBulkUploadImage.file_id,
            )
            .where(
                InspectionBulkUploadImage.upload_session_id
                == session_id
            )
            .order_by(
                InspectionBulkUploadImage.created_at.asc(),
                InspectionBulkUploadImage.id.asc(),
            )
        ).all()

    def update_bulk_upload_session(
        self,
        session: InspectionBulkUploadSession,
    ) -> InspectionBulkUploadSession:
        self.db.add(session)
        self.db.flush()
        return session

    update_session = update_bulk_upload_session

    # ── Images ───────────────────────────────────────────────────────────────

    def create_bulk_upload_image(
        self,
        image: InspectionBulkUploadImage,
    ) -> InspectionBulkUploadImage:
        self.db.add(image)
        self.db.flush()
        return image

    create_image = create_bulk_upload_image

    def create_bulk_upload_images(
        self,
        images: list[InspectionBulkUploadImage],
    ) -> list[InspectionBulkUploadImage]:
        if not images:
            return []
        self.db.add_all(images)
        self.db.flush()
        return images

    create_images = create_bulk_upload_images

    def get_bulk_upload_image_by_id(
        self,
        image_id: UUID,
        session_id: UUID,
        *,
        include_deleted: bool = False,
    ) -> InspectionBulkUploadImage | None:
        stmt = select(InspectionBulkUploadImage).where(
            InspectionBulkUploadImage.id == image_id,
            InspectionBulkUploadImage.upload_session_id == session_id,
        )
        if not include_deleted:
            stmt = stmt.where(InspectionBulkUploadImage.is_deleted.is_(False))
        return self.db.scalar(stmt)

    get_image_by_id = get_bulk_upload_image_by_id

    def get_bulk_upload_images_by_ids(
        self,
        session_id: UUID,
        image_ids: list[UUID],
        *,
        for_update: bool = False,
    ) -> list[InspectionBulkUploadImage]:
        stmt = select(InspectionBulkUploadImage).where(
            InspectionBulkUploadImage.upload_session_id == session_id,
            InspectionBulkUploadImage.id.in_(image_ids),
            InspectionBulkUploadImage.is_deleted.is_(False),
        )
        if for_update:
            stmt = stmt.with_for_update()
        return list(self.db.scalars(stmt).all())

    get_images_by_ids = get_bulk_upload_images_by_ids

    def get_bulk_upload_image_by_file_id(
        self,
        file_id: UUID,
        session_id: UUID,
        *,
        include_deleted: bool = False,
    ) -> InspectionBulkUploadImage | None:
        stmt = select(InspectionBulkUploadImage).where(
            InspectionBulkUploadImage.file_id == file_id,
            InspectionBulkUploadImage.upload_session_id == session_id,
        )
        if not include_deleted:
            stmt = stmt.where(InspectionBulkUploadImage.is_deleted.is_(False))
        return self.db.scalar(stmt)

    get_image_by_file_id = get_bulk_upload_image_by_file_id

    def get_bulk_upload_images(
        self,
        session_id: UUID,
        *,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> list[InspectionBulkUploadImage]:
        stmt = (
            select(InspectionBulkUploadImage)
            .where(InspectionBulkUploadImage.upload_session_id == session_id)
            .order_by(InspectionBulkUploadImage.created_at.asc())
        )
        if not include_deleted:
            stmt = stmt.where(InspectionBulkUploadImage.is_deleted.is_(False))
        if for_update:
            stmt = stmt.with_for_update()

        return list(self.db.scalars(stmt).all())

    get_images_for_session = get_bulk_upload_images

    def get_bulk_upload_images_with_files(
        self,
        session_id: UUID,
        *,
        include_deleted: bool = False,
    ) -> list[tuple[InspectionBulkUploadImage, FileMaster]]:
        stmt = (
            select(InspectionBulkUploadImage, FileMaster)
            .join(FileMaster, FileMaster.id == InspectionBulkUploadImage.file_id)
            .where(InspectionBulkUploadImage.upload_session_id == session_id)
            .order_by(InspectionBulkUploadImage.created_at.asc())
        )
        if not include_deleted:
            stmt = stmt.where(
                InspectionBulkUploadImage.is_deleted.is_(False),
                FileMaster.is_deleted.is_(False),
            )
        rows = self.db.execute(stmt).all()
        return [(image, file_record) for image, file_record in rows]

    get_images_with_files = get_bulk_upload_images_with_files

    def get_bulk_upload_images_by_group(
        self,
        session_id: UUID,
        image_group_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[InspectionBulkUploadImage]:
        stmt = (
            select(InspectionBulkUploadImage)
            .where(
                InspectionBulkUploadImage.upload_session_id == session_id,
                InspectionBulkUploadImage.image_group_id == image_group_id,
                InspectionBulkUploadImage.is_deleted.is_(False),
            )
            .order_by(InspectionBulkUploadImage.created_at.asc())
        )
        if for_update:
            stmt = stmt.with_for_update()

        return list(self.db.scalars(stmt).all())

    get_images_by_group = get_bulk_upload_images_by_group

    def update_bulk_upload_image(
        self,
        image: InspectionBulkUploadImage,
    ) -> InspectionBulkUploadImage:
        self.db.add(image)
        self.db.flush()
        return image

    update_image = update_bulk_upload_image

    def update_bulk_upload_images(
        self,
        images: list[InspectionBulkUploadImage],
    ) -> list[InspectionBulkUploadImage]:
        if not images:
            return []
        self.db.add_all(images)
        self.db.flush()
        return images

    update_images = update_bulk_upload_images

    def get_bulk_upload_image_by_sha256(
        self,
        session_id: UUID,
        sha256: str,
    ) -> InspectionBulkUploadImage | None:
        stmt = (
            select(InspectionBulkUploadImage)
            .join(FileMaster, FileMaster.id == InspectionBulkUploadImage.file_id)
            .where(
                InspectionBulkUploadImage.upload_session_id == session_id,
                InspectionBulkUploadImage.is_deleted.is_(False),
                FileMaster.scan_sha256 == sha256,
                FileMaster.is_deleted.is_(False),
            )
        )
        return self.db.scalar(stmt)

    get_image_by_sha256 = get_bulk_upload_image_by_sha256

    def get_bulk_upload_image_with_file(
        self,
        session_id: UUID,
        image_id: UUID,
        *,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> tuple[InspectionBulkUploadImage, FileMaster] | None:
        stmt = (
            select(InspectionBulkUploadImage, FileMaster)
            .join(FileMaster, FileMaster.id == InspectionBulkUploadImage.file_id)
            .where(
                InspectionBulkUploadImage.upload_session_id == session_id,
                InspectionBulkUploadImage.id == image_id,
            )
        )
        if not include_deleted:
            stmt = stmt.where(
                InspectionBulkUploadImage.is_deleted.is_(False),
                FileMaster.is_deleted.is_(False),
            )
        if for_update:
            stmt = stmt.with_for_update()

        row = self.db.execute(stmt).first()
        if not row:
            return None
        return row[0], row[1]

    get_image_with_file = get_bulk_upload_image_with_file

    # ── Inspection and Ticket Lookups ─────────────────────────────────────────

    def has_inspections_for_ticket(
        self,
        ticket_id: UUID,
    ) -> bool:
        stmt = (
            select(Inspection.id)
            .where(
                Inspection.ticket_id == ticket_id,
                Inspection.is_deleted.is_(False),
            )
            .limit(1)
        )
        return self.db.scalar(stmt) is not None

    def get_inspection_for_ticket(
        self,
        inspection_id: UUID,
        ticket_id: UUID,
        *,
        for_update: bool = False,
    ) -> Inspection | None:
        stmt = select(Inspection).where(
            Inspection.id == inspection_id,
            Inspection.ticket_id == ticket_id,
            Inspection.is_deleted.is_(False),
        )
        if for_update:
            stmt = stmt.with_for_update()
        return self.db.scalar(stmt)
