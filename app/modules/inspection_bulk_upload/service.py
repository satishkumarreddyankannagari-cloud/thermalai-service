import hashlib
import io
import logging
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from PIL import Image, UnidentifiedImageError
from app.modules.inspections.camera_ingestion import verified_upload
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.file_constants import FileParentType, FilePurpose
from app.common.utils import generate_uuid, utc_now
from app.core.access import can_view_all
from app.core.minio_client import (
    delete_file as minio_delete,
    get_file as minio_get_file,
)
from app.modules.inspection_bulk_upload.models import (
    InspectionBulkUploadImage,
    InspectionBulkUploadSession,
)
from app.modules.inspections.service import InspectionService
from app.modules.inspection_bulk_upload.pairing_service import (
    ImageMetadata,
    ImageMetadataExtractionError,
    ImagePairingService,
    ImageType,
    extract_image_metadata,
)
from app.modules.inspection_bulk_upload.repository import BulkUploadRepository
from app.modules.inspection_bulk_upload.schemas import (
    BulkUploadConfirmationResponse,
    BulkUploadFileResponse,
    BulkUploadImageFileResponse,
    BulkUploadImageRemovalResponse,
    BulkUploadPairMutationResponse,
    BulkUploadReviewValidationResponse,
    BulkUploadSessionDetailResponse,
    BulkUploadSessionResponse,
    PairingPreviewAmbiguousResponse,
    PairingPreviewPairResponse,
    PairingPreviewResponse,
    PairingPreviewSummary,
    PairingPreviewUnmatchedResponse,
    BulkUploadHistoryActor,
    BulkUploadHistoryDetailResponse,
    BulkUploadHistoryImage,
    BulkUploadHistoryItem,
    BulkUploadHistoryListResponse,
    BulkUploadHistoryStatus,
    BulkUploadHistorySummary,
)
from app.modules.files.file_metadata_service import FileMetadataService
from app.modules.files.models import FileMaster
from app.modules.inspections.models import Inspection
from app.modules.tickets.models import Ticket
from app.modules.users.models import User
from app.modules.upload_policies.service import validate_upload_bytes

logger = logging.getLogger(__name__)

class BulkUploadService:

    def __init__(self, db: Session):
        self.db = db
        self.repository = BulkUploadRepository(db)

    def _get_ticket_for_bulk_upload_history(
        self,
        ticket_id: UUID,
        current_user: User,
    ) -> tuple[Ticket, bool]:
        ticket = self.db.scalar(
            select(Ticket).where(
                Ticket.id == ticket_id,
                Ticket.is_deleted.is_(False),
            )
        )

        if ticket is None:
            raise HTTPException(
                status_code=404,
                detail="Ticket not found.",
            )

        view_all = can_view_all(self.db, current_user, "tickets")

        if (
            ticket.assigned_site_engineer_id != current_user.id
            and not view_all
        ):
            raise HTTPException(
                status_code=404,
                detail="Ticket not found.",
            )

        # History reads do not require SITE_VISITED or inspections.
        return ticket, view_all

    def _build_bulk_upload_history_items(
        self,
        sessions: list[InspectionBulkUploadSession],
    ) -> list[BulkUploadHistoryItem]:
        session_ids = [session.id for session in sessions]
        file_counts = (
            self.repository.get_bulk_upload_history_file_counts(
                session_ids
            )
        )

        user_ids = {
            user_id
            for session in sessions
            for user_id in (
                session.uploaded_by,
                session.confirmed_by,
            )
            if user_id is not None
        }
        actor_names = (
            self.repository.get_bulk_upload_history_actor_names(
                user_ids
            )
        )

        def actor(user_id: UUID) -> BulkUploadHistoryActor:
            return BulkUploadHistoryActor(
                id=user_id,
                display_name=actor_names.get(
                    user_id, "Unknown user"
                ),
            )

        return [
            BulkUploadHistoryItem(
                id=session.id,
                ticket_id=session.ticket_id,
                status=session.status,
                created_at=session.created_at,
                updated_at=session.updated_at,
                uploaded_by=actor(session.uploaded_by),
                confirmed_at=session.confirmed_at,
                confirmed_by=(
                    actor(session.confirmed_by)
                    if session.confirmed_by is not None
                    else None
                ),
                uploaded_file_count=file_counts.get(
                    session.id, 0
                ),
            )
            for session in sessions
        ]

    def list_bulk_upload_history(
        self,
        ticket_id: UUID,
        current_user: User,
        *,
        page: int = 1,
        page_size: int = 10,
        status: BulkUploadHistoryStatus | None = None,
    ) -> BulkUploadHistoryListResponse:
        ticket, view_all = (
            self._get_ticket_for_bulk_upload_history(
                ticket_id, current_user
            )
        )

        sessions, total, counts = (
            self.repository.get_bulk_upload_history_page(
                ticket.id,
                uploader_id=(
                    None if view_all else current_user.id
                ),
                status=status,
                page=page,
                page_size=page_size,
            )
        )

        return BulkUploadHistoryListResponse(
            items=self._build_bulk_upload_history_items(
                sessions
            ),
            total=total,
            page=page,
            page_size=page_size,
            visibility_scope=(
                "ticket" if view_all else "own_sessions"
            ),
            summary=BulkUploadHistorySummary(
                total_sessions=sum(counts.values()),
                active_sessions=sum(
                    counts.get(value, 0)
                    for value in (
                        self.repository.ACTIVE_SESSION_STATUSES
                    )
                ),
                confirmed_sessions=counts.get("CONFIRMED", 0),
                cancelled_sessions=counts.get("CANCELLED", 0),
            ),
        )

    def get_bulk_upload_history_detail(
        self,
        ticket_id: UUID,
        session_id: UUID,
        current_user: User,
    ) -> BulkUploadHistoryDetailResponse:
        ticket, _ = self._get_ticket_for_bulk_upload_history(
            ticket_id, current_user
        )

        # Retain the current uploader/view-all session access rule.
        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
        )

        if session.ticket_id != ticket.id:
            raise HTTPException(
                status_code=404,
                detail="Bulk upload session not found.",
            )

        rows = self.repository.get_bulk_upload_history_images(
            session.id
        )

        files = []
        for image, file_record in rows:
            removed = bool(
                image.is_deleted
                or file_record is None
                or file_record.is_deleted
                or session.status == "CANCELLED"
            )

            preview_url = None
            if not removed:
                preview_url = (
                    "/api/inspections/bulk-upload-sessions/"
                    f"{session.id}/images/{image.id}/content"
                )

            files.append(
                BulkUploadHistoryImage(
                    id=image.id,
                    file_id=image.file_id,
                    file_name=(
                        file_record.file_name
                        if file_record is not None
                        else None
                    ),
                    image_type=image.image_type,
                    inspection_id=image.inspection_id,
                    image_group_id=image.image_group_id,
                    pairing_status=image.pairing_status,
                    pairing_method=image.pairing_method,
                    captured_at=image.captured_at,
                    removed=removed,
                    preview_url=preview_url,
                )
            )

        return BulkUploadHistoryDetailResponse(
            session=self._build_bulk_upload_history_items(
                [session]
            )[0],
            files=files,
        )

    def _get_ticket_for_bulk_upload(
        self,
        ticket_id: UUID,
        current_user: User,
        *,
        for_update: bool = False,
        require_inspections: bool = True,
    ) -> Ticket:

        stmt = select(Ticket).where(
            Ticket.id == ticket_id,
            Ticket.is_deleted.is_(False),
        )

        if for_update:
            stmt = stmt.with_for_update()

        ticket = self.db.scalar(stmt)

        if not ticket:
            raise HTTPException(
                status_code=404,
                detail="Ticket not found.",
            )

        # Match existing ticket visibility rules.
        if (
            ticket.assigned_site_engineer_id != current_user.id
            and not can_view_all(
                self.db,
                current_user,
                "tickets",
            )
        ):
            raise HTTPException(
                status_code=404,
                detail="Ticket not found.",
            )

        normalized_status = (
            ticket.status.strip().upper().replace(" ", "_")
        )

        if normalized_status != "SITE_VISITED":
            raise HTTPException(
                status_code=409,
                detail=(
                    "Bulk image upload is only allowed "
                    "for tickets in SITE_VISITED status."
                ),
            )

        if (
            require_inspections
            and not self.repository.has_inspections_for_ticket(ticket_id)
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "No inspections could be created for this ticket. "
                    "Make sure the ticket has assets and application "
                    "types assigned."
                ),
            )

        return ticket

    def _get_bulk_upload_session_for_user(
        self,
        session_id: UUID,
        current_user: User,
        *,
        for_update: bool = False,
    ) -> InspectionBulkUploadSession:

        session = self.repository.get_bulk_upload_session(
            session_id,
            for_update=for_update,
        )

        if not session:
            raise HTTPException(
                status_code=404,
                detail="Bulk upload session not found.",
            )

        if (
            session.uploaded_by != current_user.id
            and not can_view_all(
                self.db,
                current_user,
                "tickets",
            )
        ):
            raise HTTPException(
                status_code=404,
                detail="Bulk upload session not found.",
            )

        return session

    def _to_bulk_upload_image_response(
        self,
        image: InspectionBulkUploadImage,
        file_record,
    ) -> BulkUploadImageFileResponse:

        return BulkUploadImageFileResponse(
            id=image.id,
            file_id=file_record.id,
            inspection_id=image.inspection_id,
            file_name=file_record.file_name,
            storage_url=f"/api/inspections/bulk-upload-sessions/{image.upload_session_id}/images/{image.id}/content",
            image_type=image.image_type,
            captured_at=image.captured_at,
            camera_make=image.camera_make,
            camera_model=image.camera_model,
            width=image.width,
            height=image.height,
            image_group_id=image.image_group_id,
            pairing_method=image.pairing_method,
            pairing_status=image.pairing_status,
        )

    def _to_pairing_metadata(
        self,
        image: InspectionBulkUploadImage,
        file_record,
    ) -> ImageMetadata:

        try:
            image_type = ImageType(
                (image.image_type or "unknown").strip().lower()
            )
        except ValueError:
            image_type = ImageType.UNKNOWN

        return ImageMetadata(
            file_name=file_record.file_name,

            image_type=image_type,

            captured_at=image.captured_at,
            timestamp_source=image.timestamp_source,

            sequence_prefix=image.sequence_prefix,
            sequence_number=image.sequence_number,

            camera_make=image.camera_make,
            camera_model=image.camera_model,

            width=image.width,
            height=image.height,

            orientation=None,

            classification_source=image.classification_source,

            file_id=str(image.file_id),
        )

    def _build_pairing_preview_response(
        self,
        session: InspectionBulkUploadSession,
        rows: list,
        pairing_result,
    ) -> PairingPreviewResponse:

        rows_by_file_id = {
            str(image.file_id): (image, file_record)
            for image, file_record in rows
        }

        pairs = []

        for pair in pairing_result.pairs:

            thermal_id = pair.thermal.file_id
            optical_id = pair.optical.file_id

            thermal_row = rows_by_file_id.get(thermal_id)
            optical_row = rows_by_file_id.get(optical_id)

            if not thermal_row or not optical_row:
                raise HTTPException(
                    status_code=500,
                    detail="Unable to resolve paired image records.",
                )

            thermal_image, thermal_file = thermal_row
            optical_image, optical_file = optical_row

            if (
                not thermal_image.image_group_id
                or thermal_image.image_group_id != optical_image.image_group_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Persisted image group is inconsistent.",
                )

            pairs.append(
                PairingPreviewPairResponse(
                    image_group_id=thermal_image.image_group_id,

                    thermal=self._to_bulk_upload_image_response(
                        thermal_image,
                        thermal_file,
                    ),

                    optical=self._to_bulk_upload_image_response(
                        optical_image,
                        optical_file,
                    ),

                    matched_by=pair.matched_by.upper(),

                    confidence=pair.confidence,
                )
            )

        # ---------------------------------------------------------
        # Unmatched files
        # ---------------------------------------------------------

        unmatched_files = []

        for item in pairing_result.unmatched_files:

            file_id = item.image.file_id

            row = rows_by_file_id.get(file_id)

            if not row:
                continue

            image, file_record = row

            unmatched_files.append(
                PairingPreviewUnmatchedResponse(
                    image=self._to_bulk_upload_image_response(
                        image,
                        file_record,
                    ),
                    reason=item.reason,
                )
            )

        # ---------------------------------------------------------
        # Ambiguous matches
        # ---------------------------------------------------------

        ambiguous_matches = []

        for group in pairing_result.ambiguous_matches:

            ambiguous_files = []

            for metadata in group.files:

                row = rows_by_file_id.get(metadata.file_id)

                if not row:
                    continue

                image, file_record = row

                ambiguous_files.append(
                    self._to_bulk_upload_image_response(
                        image,
                        file_record,
                    )
                )

            ambiguous_matches.append(
                PairingPreviewAmbiguousResponse(
                    files=ambiguous_files,
                    reason=group.reason,
                    matching_by=group.matching_by.upper(),
                )
            )

        summary = PairingPreviewSummary(
            total_files=pairing_result.total_files,

            matched_pairs=len(pairing_result.pairs),

            matched_files=len(pairing_result.pairs) * 2,

            unmatched_files=len(
                pairing_result.unmatched_files
            ),

            ambiguous_groups=len(
                pairing_result.ambiguous_matches
            ),

            ambiguous_files=sum(
                len(group.files)
                for group in pairing_result.ambiguous_matches
            ),
        )

        return PairingPreviewResponse(
            session_id=session.id,
            status=session.status,
            summary=summary,
            pairs=pairs,
            unmatched_files=unmatched_files,
            ambiguous_matches=ambiguous_matches,
        )

    def _get_reviewable_bulk_upload_session(
        self,
        session_id: UUID,
        current_user: User,
        for_update: bool = True,
    ):
        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
            for_update=for_update,
        )
        if session.status != "READY_FOR_REVIEW":
            raise HTTPException(
                status_code=409,
                detail=(
                    "The bulk upload session must be in "
                    "READY_FOR_REVIEW status to make corrections."
                ),
            )
        return session

    def _get_removable_bulk_upload_session(
        self,
        session_id: UUID,
        current_user: User,
        for_update: bool = True,
    ):
        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
            for_update=for_update,
        )
        if session.status not in ("UPLOADING", "READY_FOR_REVIEW"):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Images can only be removed while the session is in "
                    "UPLOADING or READY_FOR_REVIEW status."
                ),
            )
        return session

    def _get_review_images(
        self,
        session_id: UUID,
        image_ids: list[UUID],
    ):
        images = self.repository.get_bulk_upload_images_by_ids(
            session_id=session_id,
            image_ids=image_ids,
            for_update=True,
        )

        if len(images) != len(set(image_ids)):
            raise HTTPException(
                status_code=404,
                detail="One or more images were not found in this upload session.",
            )

        return images

    def _get_review_image_with_file(
        self,
        session_id: UUID,
        image_id: UUID,
    ):
        row = self.repository.get_bulk_upload_image_with_file(
            session_id=session_id,
            image_id=image_id,
            include_deleted=False,
            for_update=True,
        )

        if not row:
            raise HTTPException(
                status_code=404,
                detail="Image not found in this bulk upload session.",
            )

        return row

    def _get_target_inspection_for_session(
        self,
        session: InspectionBulkUploadSession,
        inspection_id: UUID,
    ) -> Inspection:

        inspection = self.repository.get_inspection_for_ticket(
            inspection_id=inspection_id,
            ticket_id=session.ticket_id,
            for_update=True,
        )

        if not inspection:
            raise HTTPException(
                status_code=404,
                detail=(
                    "Inspection not found in the ticket associated "
                    "with this bulk upload session."
                ),
            )

        allowed_statuses = {
            "PENDING",
            "IN_PROGRESS",
            "IMAGE_UPLOADED",
        }

        if inspection.status not in allowed_statuses:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Inspection cannot receive images while its status "
                    f"is '{inspection.status}'."
                ),
            )

        return inspection

    def _validate_pairing_candidate(
        self,
        image: InspectionBulkUploadImage,
    ):
        if image.is_deleted:
            raise HTTPException(
                status_code=404,
                detail="Image not found.",
            )

        if image.image_type not in ("flir", "optical"):
            raise HTTPException(
                status_code=409,
                detail=(
                    "The image type must be classified as FLIR or optical "
                    "before pairing."
                ),
            )

    def _detach_image_from_current_group(
        self,
        session_id: UUID,
        image: InspectionBulkUploadImage,
        now: datetime,
    ):
        if not image.image_group_id:
            return

        members = self.repository.get_bulk_upload_images_by_group(
            session_id=session_id,
            image_group_id=image.image_group_id,
            for_update=True,
        )

        if len(members) > 2:
            raise HTTPException(
                status_code=409,
                detail="The existing image group is invalid.",
            )

        for member in members:

            if member.id == image.id:
                continue

            # The selected image is being reassigned to another pair.
            # Its previous partner becomes unmatched.
            member.image_group_id = None
            member.pairing_method = None
            member.pairing_status = "UNMATCHED"
            member.updated_at = now

            # Preserve original automatic pairing provenance.
            # Preserve inspection_id because tagging is independent.

            self.repository.update_bulk_upload_image(member)

        # Remove the selected image from its previous current group.
        image.image_group_id = None
        image.pairing_method = None
        image.pairing_status = "UNMATCHED"
        image.updated_at = now

    def _validate_bulk_upload_images(
        self,
        session: InspectionBulkUploadSession,
        images: list[InspectionBulkUploadImage],
        for_update: bool = False,
    ):
        # The repository returns active images by default.
        # Removed (soft-deleted) images are intentionally excluded.
        included = images

        unresolved_files = []
        unknown_type_files = []
        untagged_files = []
        invalid_groups = []
        invalid_inspection_assignments = []
        invalid_file_records = []
        errors = []

        if not included:
            errors.append(
                "At least one active image is required for confirmation."
            )

        # ---------------------------------------------------------
        # 1. Validate image state and collect current groups.
        # ---------------------------------------------------------

        groups = defaultdict(list)

        for image in included:

            if image.image_type not in ("flir", "optical"):
                unknown_type_files.append(image.id)

            if image.inspection_id is None:
                untagged_files.append(image.id)

            if image.pairing_status in ("UNMATCHED", "AMBIGUOUS"):
                unresolved_files.append(image.id)

            elif image.pairing_status in (
                "AUTO_MATCHED",
                "MANUAL_MATCHED",
                "SINGLE",
            ):
                if image.image_group_id is None:
                    invalid_groups.append(image.id)
                else:
                    groups[image.image_group_id].append(image)

            else:
                invalid_groups.append(image.id)

        # ---------------------------------------------------------
        # 2. Validate current image groups.
        # ---------------------------------------------------------

        for group_id, members in groups.items():

            # A single-image group must explicitly be SINGLE.
            if len(members) == 1:

                if members[0].pairing_status != "SINGLE":
                    invalid_groups.append(group_id)

                continue

            # A paired group must contain one FLIR and one optical image.
            if len(members) == 2:

                statuses = {
                    member.pairing_status
                    for member in members
                }

                image_types = {
                    member.image_type
                    for member in members
                }

                valid_statuses = {
                    "AUTO_MATCHED",
                    "MANUAL_MATCHED",
                }

                if (
                    len(statuses) != 1
                    or not statuses.issubset(valid_statuses)
                    or image_types != {"flir", "optical"}
                ):
                    invalid_groups.append(group_id)

                continue

            # A group may contain at most two files.
            invalid_groups.append(group_id)

        # ---------------------------------------------------------
        # 3. Validate target inspections.
        # ---------------------------------------------------------

        inspection_ids = {
            image.inspection_id
            for image in included
            if image.inspection_id is not None
        }

        inspections = []

        if inspection_ids:

            inspection_stmt = select(Inspection).where(
                Inspection.id.in_(inspection_ids),
                Inspection.ticket_id == session.ticket_id,
                Inspection.is_deleted.is_(False),
            )

            if for_update:
                inspection_stmt = inspection_stmt.with_for_update()

            inspections = list(
                self.db.scalars(inspection_stmt).all()
            )

        inspection_map = {
            inspection.id: inspection
            for inspection in inspections
        }

        allowed_inspection_statuses = {
            "PENDING",
            "IN_PROGRESS",
            "IMAGE_UPLOADED",
        }

        for image in included:

            inspection = inspection_map.get(
                image.inspection_id
            )

            if image.inspection_id is not None and not inspection:
                invalid_inspection_assignments.append(image.id)
                continue

            if (
                inspection
                and inspection.status not in allowed_inspection_statuses
            ):
                invalid_inspection_assignments.append(image.id)

        # ---------------------------------------------------------
        # 4. Validate underlying FileMaster records.
        # ---------------------------------------------------------

        file_ids = {
            image.file_id
            for image in included
        }

        file_records = []

        if file_ids:

            file_stmt = select(FileMaster).where(
                FileMaster.id.in_(file_ids),
                FileMaster.is_deleted.is_(False),
            )

            if for_update:
                file_stmt = file_stmt.with_for_update()

            file_records = list(
                self.db.scalars(file_stmt).all()
            )

        file_map = {
            file_record.id: file_record
            for file_record in file_records
        }

        for image in included:

            file_record = file_map.get(image.file_id)

            if (
                file_record is None
                or file_record.parent_type
                != FileParentType.INSPECTION_BULK_UPLOAD_SESSIONS.value
                or file_record.parent_id != session.id
                or file_record.purpose != FilePurpose.INSPECTION_IMAGE.value
                or file_record.scan_status != "CLEAN"
            ):
                invalid_file_records.append(image.id)

        # ---------------------------------------------------------
        # 5. Construct validation messages.
        # ---------------------------------------------------------

        if unresolved_files:
            errors.append(
                "Some images still have unresolved pairing states."
            )

        if unknown_type_files:
            errors.append(
                "Some images still have an unknown image type."
            )

        if untagged_files:
            errors.append(
                "Some images are not assigned to inspections."
            )

        if invalid_groups:
            errors.append(
                "One or more image groups are invalid."
            )

        if invalid_inspection_assignments:
            errors.append(
                "One or more images have an invalid inspection assignment "
                "or target inspection status."
            )

        if invalid_file_records:
            errors.append(
                "One or more underlying file records are missing, deleted, "
                "not owned by this session, or are not cleanly scanned."
            )

        validation = BulkUploadReviewValidationResponse(
            session_id=session.id,

            can_confirm=not errors,

            total_files=len(images),
            included_files=len(included),

            unresolved_files=unresolved_files,
            unknown_type_files=unknown_type_files,
            untagged_files=untagged_files,
            invalid_groups=invalid_groups,

            invalid_inspection_assignments=(
                invalid_inspection_assignments
            ),

            invalid_file_records=invalid_file_records,

            errors=errors,
        )

        return validation, inspection_map, file_map

    def _build_manual_pair_response(
        self,
        session_id: UUID,
        image_group_id: UUID,
        image_ids: list[UUID],
    ) -> BulkUploadPairMutationResponse:

        rows = self.repository.get_bulk_upload_images_with_files(
            session_id=session_id,
        )

        rows_by_image_id = {
            image.id: (image, file_record)
            for image, file_record in rows
        }

        response_images = []

        for image_id in image_ids:
            row = rows_by_image_id.get(image_id)

            if not row:
                raise HTTPException(
                    status_code=404,
                    detail="Unable to retrieve the updated paired images.",
                )

            image, file_record = row

            response_images.append(
                self._to_bulk_upload_image_response(
                    image,
                    file_record,
                )
            )

        return BulkUploadPairMutationResponse(
            image_group_id=image_group_id,
            pairing_status="MANUAL_MATCHED",
            images=response_images,
        )

    def create_bulk_upload_session(
        self,
        ticket_id: UUID,
        current_user: User,
    ) -> BulkUploadSessionResponse:

        ticket = self._get_ticket_for_bulk_upload(
            ticket_id=ticket_id,
            current_user=current_user,
            for_update=True,
            require_inspections=False,
        )

        if not self.repository.has_inspections_for_ticket(ticket.id):
            InspectionService(self.db).start_inspection(ticket.id)

        ticket = self._get_ticket_for_bulk_upload(
            ticket_id=ticket_id,
            current_user=current_user,
            for_update=True,
        )

        # Check whether an active session already exists.
        existing_session = (
            self.repository.get_active_bulk_upload_session_for_ticket(
                ticket_id=ticket.id,
                for_update=True,
            )
        )
        if existing_session:
            self.db.rollback()
            raise HTTPException(
                status_code=409,
                detail=(
                    "An active bulk upload session already exists "
                    "for this ticket. Please resume the existing session."
                ),
            )
        now = utc_now()
        session = InspectionBulkUploadSession(
            id=generate_uuid(),
            ticket_id=ticket.id,
            uploaded_by=current_user.id,
            status="UPLOADING",
            created_at=now,
            updated_at=now,
            confirmed_at=None,
            confirmed_by=None,
            is_deleted=False,
            deleted_at=None,
        )
        try:
            self.repository.create_bulk_upload_session(session)
            self.db.commit()
            self.db.refresh(session)
            return BulkUploadSessionResponse.model_validate(session)

        except Exception:
            self.db.rollback()
            logger.exception(
                "Failed to create bulk upload session | ticket_id=%s",
                ticket_id,
            )
            raise

    def get_current_bulk_upload_session_detail(
        self,
        ticket_id: UUID,
        current_user: User,
    ) -> BulkUploadSessionDetailResponse | None:

        # Reading a session remains allowed after confirmation advances the ticket.
        ticket, _ = self._get_ticket_for_bulk_upload_history(
            ticket_id=ticket_id,
            current_user=current_user,
        )

        # 1. Prefer an active session.
        session = (
            self.repository.get_active_bulk_upload_session_for_ticket(
                ticket_id=ticket.id,
            )
        )

        # 2. Otherwise retrieve the latest historical session.
        if not session:
            session = (
                self.repository.get_latest_bulk_upload_session_for_ticket(
                    ticket_id=ticket.id,
                )
            )

        # 3. No session exists.
        if not session:
            return None

        # Preserve existing session-owner access rules.
        session = self._get_bulk_upload_session_for_user(
            session_id=session.id,
            current_user=current_user,
        )

        # 4. Retrieve all active image records.
        rows = self.repository.get_bulk_upload_images_with_files(
            session_id=session.id,
        )

        files = [
            self._to_bulk_upload_image_response(
                image,
                file_record,
            )
            for image, file_record in rows
        ]

        # 5. Return session + files.
        return BulkUploadSessionDetailResponse(
            session=BulkUploadSessionResponse.model_validate(session),
            files=files,
        )

    def reopen_bulk_upload_for_more_files(
        self,
        session_id: UUID,
        current_user: User,
    ):
        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )
        if session.status != "READY_FOR_REVIEW":
            raise HTTPException(
                status_code=409,
                detail=(
                    "More images can be added only while the session "
                    "is ready for review."
                ),
            )
        session.status = "UPLOADING"
        session.updated_at = utc_now()
        self.repository.update_bulk_upload_session(session)
        self.db.commit()
        self.db.refresh(session)
        return BulkUploadSessionResponse.model_validate(session)

    def upload_bulk_upload_file(
        self,
        session_id: UUID,
        file_name: str,
        file_bytes: bytes,
        current_user: User,
    ) -> BulkUploadFileResponse:

        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        if session.status != "UPLOADING":
            raise HTTPException(
                status_code=409,
                detail=(
                    "Files can only be uploaded "
                    "while the session is in UPLOADING status."
                ),
            )

        # Verify that the ticket is still in the expected workflow stage.
        ticket = self.db.get(Ticket, session.ticket_id)

        if not ticket or ticket.is_deleted:
            raise HTTPException(
                status_code=404,
                detail="Associated ticket not found.",
            )

        normalized_status = (
            ticket.status.strip().upper().replace(" ", "_")
        )

        if normalized_status != "SITE_VISITED":
            raise HTTPException(
                status_code=409,
                detail="Ticket is no longer in SITE_VISITED status.",
            )

        if not file_bytes:
            raise HTTPException(
                status_code=400,
                detail="Uploaded image is empty.",
            )

        file_name = Path(file_name).name.strip()

        if not file_name:
            raise HTTPException(
                status_code=400,
                detail="Valid file name is required.",
            )

        file_name = file_name[:255]
        validate_upload_bytes(
            self.db,
            file_name=file_name,
            content_type=None,
            content=file_bytes,
            category_key="INSPECTION_BULK_IMAGE",
        )

        # ---------------------------------------------------------
        # 1. Verify actual image content using Pillow.
        # ---------------------------------------------------------

        try:
            with Image.open(io.BytesIO(file_bytes)) as probe:
                image_format = probe.format
                probe.verify()

        except (
            UnidentifiedImageError,
            OSError,
            ValueError,
            Image.DecompressionBombError,
        ) as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid or corrupted image file.",
            ) from exc

        # Current frontend and supported test samples use JPEG/PNG.
        format_details = {
            "JPEG": ("jpg", "image/jpeg"),
            "PNG": ("png", "image/png"),
        }

        if image_format not in format_details:
            raise HTTPException(
                status_code=415,
                detail=(
                    "Unsupported image format. "
                    "Only JPEG and PNG images are accepted."
                ),
            )

        extension, mime_type = format_details[image_format]

        file_size = len(file_bytes)

        # ---------------------------------------------------------
        # 2. Generate file UUID and calculate SHA-256.
        # ---------------------------------------------------------

        file_id = generate_uuid()

        scan_sha256 = hashlib.sha256(
            file_bytes
        ).hexdigest()

        existing = self.repository.get_bulk_upload_image_by_sha256(
            session_id=session_id,
            sha256=scan_sha256,
        )

        if existing:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This image has already been uploaded "
                    "in the current bulk upload session."
                ),
            )

        # ---------------------------------------------------------
        # 3. Extract EXIF and filename metadata using Phase 1.
        # ---------------------------------------------------------

        try:
            image_metadata = extract_image_metadata(
                file_bytes,
                file_name=file_name,
                file_id=str(file_id),
            )

        except ImageMetadataExtractionError as exc:
            raise HTTPException(
                status_code=400,
                detail=str(exc),
            ) from exc

        # ---------------------------------------------------------
        # 4. Generate unique MinIO storage path.
        # ---------------------------------------------------------

        storage_path = (
            f"inspection-bulk-upload-sessions/"
            f"{session_id}/"
            f"{file_id}.{extension}"
        )

        object_uploaded = False
        now = utc_now()

        try:
            # -----------------------------------------------------
            # 5. Upload original image bytes to MinIO.
            # -----------------------------------------------------

            verified_upload(
                file_object=io.BytesIO(file_bytes),
                object_name=storage_path,
                content_type=mime_type,
                file_size=file_size,
            )

            object_uploaded = True

            # -----------------------------------------------------
            # 6. Create generic FileMaster metadata.
            # -----------------------------------------------------

            file_record = FileMetadataService.record_upload(
                db=self.db,

                parent_type=(
                    FileParentType.INSPECTION_BULK_UPLOAD_SESSIONS
                ),

                parent_id=session_id,

                purpose=FilePurpose.INSPECTION_IMAGE.value,

                file_name=file_name,
                mime_type=mime_type,
                file_size=file_size,

                storage_path=storage_path,

                uploaded_by=current_user.id,
                file_id=file_id,

                scan_status="CLEAN",
                scan_sha256=scan_sha256,
            )

            # -----------------------------------------------------
            # 7. Create inspection-specific image metadata.
            # -----------------------------------------------------

            image_record = InspectionBulkUploadImage(
                id=generate_uuid(),

                file_id=file_id,
                upload_session_id=session_id,

                inspection_id=None,

                image_type=image_metadata.image_type.value,

                captured_at=image_metadata.captured_at,
                timestamp_source=image_metadata.timestamp_source,

                sequence_prefix=image_metadata.sequence_prefix,
                sequence_number=image_metadata.sequence_number,

                camera_make=image_metadata.camera_make,
                camera_model=image_metadata.camera_model,

                width=image_metadata.width,
                height=image_metadata.height,

                classification_source=(
                    image_metadata.classification_source
                ),

                image_group_id=None,
                pairing_method=None,

                initial_image_group_id=None,
                initial_pairing_method=None,

                pairing_status="UNMATCHED",

                created_at=now,
                updated_at=now,

                is_deleted=False,
                deleted_at=None,
            )

            self.repository.create_bulk_upload_image(
                image_record
            )

            # Update session activity.
            session.updated_at = now

            self.repository.update_bulk_upload_session(
                session
            )

            # -----------------------------------------------------
            # 8. Commit database records.
            # -----------------------------------------------------

            self.db.commit()

            self.db.refresh(file_record)
            self.db.refresh(image_record)

            return BulkUploadFileResponse(
                session_id=session_id,
                image=self._to_bulk_upload_image_response(
                    image_record,
                    file_record,
                ),
            )

        except Exception:
            self.db.rollback()

            # If the database operation fails after MinIO upload,
            # remove the orphaned physical object.
            if object_uploaded:
                try:
                    minio_delete(storage_path)

                except Exception:
                    logger.exception(
                        "Failed to clean up MinIO object after upload failure | "
                        "storage_path=%s",
                        storage_path,
                    )

            logger.exception(
                "Bulk image upload failed | session_id=%s | file=%s",
                session_id,
                file_name,
            )

            raise

    def generate_bulk_upload_pairing_preview(
        self,
        session_id: UUID,
        current_user: User,
    ) -> PairingPreviewResponse:

        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        if session.status != "UPLOADING":
            raise HTTPException(
                status_code=409,
                detail=(
                    "Automatic pairing preview can only be generated "
                    "once while the session is in UPLOADING status. "
                    "Use the session detail endpoint to retrieve the "
                    "current review state."
                ),
            )

        # ---------------------------------------------------------
        # 1. Get every active image and its FileMaster record.
        # ---------------------------------------------------------

        rows = self.repository.get_bulk_upload_images_with_files(
            session_id=session_id,
        )

        if not rows:
            raise HTTPException(
                status_code=400,
                detail="No images have been uploaded in this session.",
            )

        # ---------------------------------------------------------
        # 2. Convert database records into Phase 1 metadata.
        # ---------------------------------------------------------

        metadata = [
            self._to_pairing_metadata(image, file_record)
            for image, file_record in rows
        ]

        # ---------------------------------------------------------
        # 3. Run the automatic pairing engine.
        # ---------------------------------------------------------

        pairing_service = ImagePairingService()

        pairing_result = pairing_service.pair_images(
            metadata
        )

        now = utc_now()

        try:
            # -----------------------------------------------------
            # 4. Mark session as processing.
            # -----------------------------------------------------

            session.status = "PROCESSING"
            session.updated_at = now

            self.repository.update_bulk_upload_session(
                session
            )

            # -----------------------------------------------------
            # 5. Reset automatic pairing metadata.
            # -----------------------------------------------------

            for image, _ in rows:

                image.image_group_id = None

                image.pairing_method = None

                image.initial_image_group_id = None

                image.initial_pairing_method = None

                image.pairing_status = "UNMATCHED"

                image.updated_at = now

            images_by_file_id = {
                str(image.file_id): image
                for image, _ in rows
            }

            # -----------------------------------------------------
            # 6. Persist successful automatic pairs.
            # -----------------------------------------------------

            for pair in pairing_result.pairs:

                thermal = images_by_file_id.get(
                    pair.thermal.file_id
                )

                optical = images_by_file_id.get(
                    pair.optical.file_id
                )

                if not thermal or not optical:
                    raise ValueError(
                        "Pairing result references an unknown file."
                    )

                group_id = generate_uuid()

                pairing_method = pair.matched_by.upper()

                for image in (thermal, optical):

                    image.image_group_id = group_id

                    image.pairing_method = pairing_method

                    image.initial_image_group_id = group_id

                    image.initial_pairing_method = pairing_method

                    image.pairing_status = "AUTO_MATCHED"

                    image.updated_at = now

            # -----------------------------------------------------
            # 7. Persist ambiguous matches.
            # -----------------------------------------------------

            for group in pairing_result.ambiguous_matches:

                for metadata_item in group.files:

                    image = images_by_file_id.get(
                        metadata_item.file_id
                    )

                    if not image:
                        continue

                    image.pairing_status = "AMBIGUOUS"

                    image.pairing_method = (
                        group.matching_by.upper()
                    )

                    image.updated_at = now

            # -----------------------------------------------------
            # 8. Unmatched files remain UNMATCHED.
            # -----------------------------------------------------

            # No image group is created for an unmatched image.
            # The engineer will later be able to pair it manually
            # or convert it into an independent single-image group.

            self.repository.update_bulk_upload_images(
                list(images_by_file_id.values())
            )

            # -----------------------------------------------------
            # 9. Move the session to READY_FOR_REVIEW.
            # -----------------------------------------------------

            session.status = "READY_FOR_REVIEW"
            session.updated_at = now

            self.repository.update_bulk_upload_session(
                session
            )

            self.db.commit()

            self.db.refresh(session)

            # -----------------------------------------------------
            # 10. Return pairing preview.
            # -----------------------------------------------------

            return self._build_pairing_preview_response(
                session,
                rows,
                pairing_result,
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to generate bulk pairing preview | session_id=%s",
                session_id,
            )

            raise

    def get_bulk_upload_session_detail(
        self,
        session_id: UUID,
        current_user: User,
    ) -> BulkUploadSessionDetailResponse:

        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
        )

        rows = self.repository.get_bulk_upload_images_with_files(
            session_id=session_id,
        )

        files = [
            self._to_bulk_upload_image_response(
                image,
                file_record,
            )
            for image, file_record in rows
        ]

        return BulkUploadSessionDetailResponse(
            session=BulkUploadSessionResponse.model_validate(
                session
            ),
            files=files,
        )

    def confirm_bulk_upload_session(
        self,
        session_id: UUID,
        current_user: User,
    ) -> BulkUploadConfirmationResponse:

        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        # ---------------------------------------------------------
        # 1. Idempotency: return the existing result if confirmed.
        # ---------------------------------------------------------

        if session.status == "CONFIRMED":

            images = self.repository.get_bulk_upload_images(
                session_id=session.id,
            )

            affected_inspection_ids = {
                image.inspection_id
                for image in images
                if image.inspection_id is not None
            }

            return BulkUploadConfirmationResponse(
                session=BulkUploadSessionResponse.model_validate(session),
                ticket_id=session.ticket_id,
                confirmed_file_count=len(images),
                updated_inspection_ids=sorted(
                    affected_inspection_ids,
                    key=str,
                ),
            )

        if session.status != "READY_FOR_REVIEW":
            raise HTTPException(
                status_code=409,
                detail=(
                    "Only READY_FOR_REVIEW sessions can be confirmed."
                ),
            )

        try:
            # -----------------------------------------------------
            # 2. Lock and validate the ticket.
            # -----------------------------------------------------
            # This checks that the ticket is still SITE_VISITED
            # and that the current user can access it.
            #
            # It does NOT update the ticket status.
            # -----------------------------------------------------

            ticket = self._get_ticket_for_bulk_upload(
                ticket_id=session.ticket_id,
                current_user=current_user,
                for_update=True,
            )

            # -----------------------------------------------------
            # 3. Lock active image metadata records.
            # -----------------------------------------------------

            images = self.repository.get_bulk_upload_images(
                session_id=session.id,
                for_update=True,
            )

            # -----------------------------------------------------
            # 4. Validate the complete batch with locks.
            # -----------------------------------------------------

            validation, inspection_map, file_map = (
                self._validate_bulk_upload_images(
                    session=session,
                    images=images,
                    for_update=True,
                )
            )

            if not validation.can_confirm:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": (
                            "The bulk upload session cannot be confirmed."
                        ),
                        "validation": validation.model_dump(mode="json"),
                    },
                )

            now = utc_now()

            # -----------------------------------------------------
            # 5. Reassign active FileMaster ownership to inspections.
            # -----------------------------------------------------

            for image in images:

                file_record = file_map[image.file_id]

                file_record.parent_type = (
                    FileParentType.INSPECTIONS.value
                )

                file_record.parent_id = image.inspection_id
                file_record.updated_at = now

                image.updated_at = now

            # -----------------------------------------------------
            # 6. Update only inspections receiving images.
            # -----------------------------------------------------

            affected_inspection_ids = {
                image.inspection_id
                for image in images
                if image.inspection_id is not None
            }

            for inspection_id in affected_inspection_ids:

                inspection = inspection_map[inspection_id]

                if inspection.status in ("PENDING", "IN_PROGRESS"):
                    inspection.status = "IMAGE_UPLOADED"
                    inspection.updated_at = now

            # -----------------------------------------------------
            # 7. Mark the bulk upload session confirmed.
            # -----------------------------------------------------

            session.status = "CONFIRMED"
            session.confirmed_at = now
            session.confirmed_by = current_user.id
            session.updated_at = now

            self.repository.update_bulk_upload_session(session)

            # -----------------------------------------------------
            # 8. Commit all changes together.
            # -----------------------------------------------------
            # FileMaster ownership
            # Inspection statuses
            # Session confirmation
            #
            # Ticket status moves only when every inspection has reached
            # the same step. One confirmed pair does not finish the ticket.
            from app.modules.inspections.service import InspectionService
            InspectionService(self.db)._sync_ticket_from_inspections(session.ticket_id)

            self.db.commit()

            self.db.refresh(session)

            # Read FLIR temperatures from the images now attached to inspections.
            # Best-effort: a failed read never undoes or blocks the confirmation.
            from app.modules.radiometric.service import RadiometricService
            radiometric_service = RadiometricService(self.db)
            for image in images:
                if image.inspection_id is not None:
                    radiometric_service.extract_stored_best_effort(
                        image.inspection_id,
                        image.file_id,
                        current_user,
                    )

            return BulkUploadConfirmationResponse(
                session=BulkUploadSessionResponse.model_validate(session),
                ticket_id=ticket.id,
                confirmed_file_count=len(images),
                updated_inspection_ids=sorted(
                    affected_inspection_ids,
                    key=str,
                ),
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to confirm bulk upload session | session_id=%s",
                session_id,
            )

            raise

    def remove_bulk_upload_image(
        self,
        session_id: UUID,
        image_id: UUID,
        current_user: User,
    ) -> BulkUploadImageRemovalResponse:

        session = self._get_removable_bulk_upload_session(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        # Retrieve the row including soft-deleted records so a repeated
        # DELETE request can return an idempotent response.
        row = self.repository.get_bulk_upload_image_with_file(
            session_id=session_id,
            image_id=image_id,
            include_deleted=True,
            for_update=True,
        )

        if not row:
            raise HTTPException(
                status_code=404,
                detail="Image not found in this bulk upload session.",
            )

        image, file_record = row

        expected_parent_type = (
            FileParentType.INSPECTION_BULK_UPLOAD_SESSIONS.value
        )

        if (
            file_record.parent_type != expected_parent_type
            or file_record.parent_id != session.id
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "The image file is not owned by this bulk upload session."
                ),
            )

        # ---------------------------------------------------------
        # 1. Idempotency: both records are already soft-deleted.
        # ---------------------------------------------------------

        if image.is_deleted and file_record.is_deleted:
            return BulkUploadImageRemovalResponse(
                session_id=session_id,
                image_id=image_id,
                removed_from_active_session=True,
                database_records_soft_deleted=True,
                minio_object_retained=False,
                minio_object_deleted=True,
                message=(
                    "Image was already removed from the active session. "
                ),
            )

        now = utc_now()

        affected_image_id = None
        affected_image_status = None

        storage_key = file_record.storage_path

        try:
            # -----------------------------------------------------
            # 2. Delete the physical file from MinIO first.
            # -----------------------------------------------------

            try:
                minio_delete(storage_key)
                logger.info(
                    "Bulk upload image deleted from MinIO | "
                    "session_id=%s | image_id=%s | storage_key=%s",
                    session_id,
                    image_id,
                    storage_key,
                )
            except Exception as exc:
                logger.exception(
                    "Failed to delete bulk upload image from MinIO | "
                    "session_id=%s | image_id=%s | storage_key=%s",
                    session_id,
                    image_id,
                    storage_key,
                )
                raise HTTPException(
                    status_code=500,
                    detail="Failed to delete image file from storage.",
                ) from exc

            # -----------------------------------------------------
            # 3. If this image belongs to a pair, reset its partner.
            # -----------------------------------------------------

            if not image.is_deleted and image.image_group_id:

                group_images = (
                    self.repository.get_bulk_upload_images_by_group(
                        session_id=session_id,
                        image_group_id=image.image_group_id,
                        for_update=True,
                    )
                )

                if len(group_images) > 2:
                    raise HTTPException(
                        status_code=409,
                        detail="The existing image group is invalid.",
                    )

                for member in group_images:

                    if member.id == image.id:
                        continue

                    # The active partner no longer has its counterpart.
                    member.image_group_id = None
                    member.pairing_method = None
                    member.pairing_status = "UNMATCHED"
                    member.updated_at = now

                    # Preserve original pairing provenance.
                    # Preserve its inspection_id because inspection
                    # assignment is independent of pairing.

                    affected_image_id = member.id
                    affected_image_status = member.pairing_status

                    self.repository.update_bulk_upload_image(member)

            # -----------------------------------------------------
            # 3. Soft-delete the selected image metadata.
            # -----------------------------------------------------

            image.is_deleted = True
            image.deleted_at = now
            image.updated_at = now

            # -----------------------------------------------------
            # 4. Soft-delete the associated FileMaster metadata.
            # -----------------------------------------------------

            file_record.is_deleted = True
            file_record.deleted_at = now
            file_record.updated_at = now

            # Physical file in MinIO was deleted above.
            # Database records are soft-deleted for audit history.

            session.updated_at = now

            self.repository.update_bulk_upload_image(image)

            # Only a review-stage session with no images left goes back to
            # uploading. An UPLOADING session simply stays UPLOADING.
            session_reopened = False
            if session.status == "READY_FOR_REVIEW":
                remaining_images = self.repository.get_bulk_upload_images(session_id)
                if not remaining_images:
                    session.status = "UPLOADING"
                    session_reopened = True

            self.repository.update_bulk_upload_session(session)

            self.db.commit()

            return BulkUploadImageRemovalResponse(
                session_id=session_id,
                image_id=image_id,
                removed_from_active_session=True,
                database_records_soft_deleted=True,
                minio_object_retained=False,
                minio_object_deleted=True,
                affected_image_id=affected_image_id,
                affected_image_status=affected_image_status,
                message=(
                    "Last image removed. The session is back in the uploading stage."
                    if session_reopened
                    else "Image was removed from the active session."
                ),
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to soft-delete bulk upload image | "
                "session_id=%s | image_id=%s",
                session_id,
                image_id,
            )

            raise

    def stream_bulk_upload_image(
        self,
        session_id: UUID,
        image_id: UUID,
        current_user: User,
    ) -> StreamingResponse:
        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
        )

        row = self.repository.get_bulk_upload_image_with_file(
            session_id=session_id,
            image_id=image_id,
            include_deleted=False,
        )
        if not row:
            raise HTTPException(
                status_code=404,
                detail="Image not found in this bulk upload session.",
            )

        image, file_record = row

        try:
            file_obj = minio_get_file(file_record.storage_path)

            def iterfile():
                try:
                    while True:
                        chunk = file_obj.read(64 * 1024)
                        if not chunk:
                            break
                        yield chunk
                finally:
                    file_obj.close()
                    file_obj.release_conn()

            return StreamingResponse(
                iterfile(),
                media_type=file_record.mime_type or "image/jpeg",
                headers={
                    "Content-Disposition": f'inline; filename="{file_record.file_name}"',
                    "Cache-Control": "private, max-age=86400",
                },
            )
        except Exception:
            logger.exception(
                "Failed to stream bulk upload image from storage | "
                "session_id=%s | image_id=%s | storage_path=%s",
                session_id,
                image_id,
                file_record.storage_path,
            )
            raise HTTPException(
                status_code=500,
                detail="Failed to retrieve image from storage.",
            )

    def update_bulk_upload_image_classification(
        self,
        session_id: UUID,
        image_id: UUID,
        image_type: str,
        current_user: User,
    ) -> BulkUploadImageFileResponse:

        session = self._get_reviewable_bulk_upload_session(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        image, file_record = self._get_review_image_with_file(
            session_id=session_id,
            image_id=image_id,
        )

        image_type = image_type.strip().lower()

        if image_type not in ("flir", "optical"):
            raise HTTPException(
                status_code=400,
                detail="Image type must be either 'flir' or 'optical'.",
            )

        now = utc_now()

        try:
            # If the classification actually changes, the old pairing
            # may no longer be valid. Detach it from its current group.
            if image.image_type != image_type:

                if image.image_group_id:
                    self._detach_image_from_current_group(
                        session_id=session_id,
                        image=image,
                        now=now,
                    )

                image.image_group_id = None
                image.pairing_method = None
                image.pairing_status = "UNMATCHED"

            image.image_type = image_type
            image.classification_source = "MANUAL"
            image.updated_at = now

            session.updated_at = now

            self.repository.update_bulk_upload_image(image)
            self.repository.update_bulk_upload_session(session)

            self.db.commit()
            self.db.refresh(image)
            self.db.refresh(file_record)

            return self._to_bulk_upload_image_response(
                image,
                file_record,
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to update image classification | "
                "session_id=%s | image_id=%s",
                session_id,
                image_id,
            )

            raise

    def create_manual_image_pair(
        self,
        session_id: UUID,
        thermal_image_id: UUID,
        optical_image_id: UUID,
        current_user: User,
    ) -> BulkUploadPairMutationResponse:

        session = self._get_reviewable_bulk_upload_session(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        if thermal_image_id == optical_image_id:
            raise HTTPException(
                status_code=400,
                detail="Thermal and optical image IDs must be different.",
            )

        images = self._get_review_images(
            session_id=session_id,
            image_ids=[
                thermal_image_id,
                optical_image_id,
            ],
        )

        images_by_id = {
            image.id: image
            for image in images
        }

        thermal = images_by_id[thermal_image_id]
        optical = images_by_id[optical_image_id]

        self._validate_pairing_candidate(thermal)
        self._validate_pairing_candidate(optical)

        if thermal.image_type != "flir":
            raise HTTPException(
                status_code=409,
                detail="Selected thermal image is not classified as FLIR.",
            )

        if optical.image_type != "optical":
            raise HTTPException(
                status_code=409,
                detail="Selected optical image is not classified as optical.",
            )

        # If the two images are already members of the same pair,
        # don't create another group for the same relationship.
        if (
            thermal.image_group_id is not None
            and thermal.image_group_id == optical.image_group_id
        ):
            members = self.repository.get_bulk_upload_images_by_group(
                session_id=session_id,
                image_group_id=thermal.image_group_id,
                for_update=True,
            )

            if (
                len(members) == 2
                and {member.id for member in members}
                == {thermal_image_id, optical_image_id}
                and thermal.pairing_status
                in ("AUTO_MATCHED", "MANUAL_MATCHED")
                and optical.pairing_status == thermal.pairing_status
            ):
                return self._build_manual_pair_response(
                    session_id=session_id,
                    image_group_id=thermal.image_group_id,
                    image_ids=[
                        thermal_image_id,
                        optical_image_id,
                    ],
                )

            raise HTTPException(
                status_code=409,
                detail="The selected images are already paired.",
            )

        now = utc_now()

        try:
            # Detach the selected thermal image from its previous group.
            self._detach_image_from_current_group(
                session_id=session_id,
                image=thermal,
                now=now,
            )

            # Detach the selected optical image from its previous group.
            self._detach_image_from_current_group(
                session_id=session_id,
                image=optical,
                now=now,
            )

            # Any previous partners have now become UNMATCHED.
            # Create the new current pair group.
            new_group_id = generate_uuid()

            for image in (thermal, optical):
                image.image_group_id = new_group_id
                image.pairing_method = "MANUAL"
                image.pairing_status = "MANUAL_MATCHED"
                image.updated_at = now

            # Do not modify:
            # image.initial_image_group_id
            # image.initial_pairing_method
            #
            # Preserve each image's independent inspection_id.

            self.repository.update_bulk_upload_images(
                [thermal, optical]
            )

            session.updated_at = now
            self.repository.update_bulk_upload_session(session)

            self.db.commit()

            return self._build_manual_pair_response(
                session_id=session_id,
                image_group_id=new_group_id,
                image_ids=[
                    thermal_image_id,
                    optical_image_id,
                ],
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to create manual image pair | session_id=%s",
                session_id,
            )

            raise

    def mark_bulk_upload_image_standalone(
        self,
        session_id: UUID,
        image_id: UUID,
        current_user: User,
    ) -> BulkUploadImageFileResponse:

        session = self._get_reviewable_bulk_upload_session(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        image, file_record = self._get_review_image_with_file(
            session_id=session_id,
            image_id=image_id,
        )

        # 1. Validate image classification.
        if image.image_type not in ("flir", "optical"):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Classify the image as FLIR or optical "
                    "before marking it standalone."
                ),
            )

        # 2. Do not allow an image from an existing pair
        #    to be independently converted into a standalone image.
        if image.pairing_status in (
            "AUTO_MATCHED",
            "MANUAL_MATCHED",
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "This image belongs to an existing pair. "
                    "Use manual re-pairing to correct its pairing."
                ),
            )

        if image.pairing_status not in (
            "UNMATCHED",
            "AMBIGUOUS",
            "SINGLE",
        ):
            raise HTTPException(
                status_code=409,
                detail="Image cannot be marked standalone in its current state.",
            )

        # 3. IDEMPOTENCY CHECK
        #    If it is already SINGLE and has a group ID,
        #    verify that its group contains exactly one active image.
        if (
            image.pairing_status == "SINGLE"
            and image.image_group_id is not None
        ):
            members = self.repository.get_bulk_upload_images_by_group(
                session_id=session_id,
                image_group_id=image.image_group_id,
                for_update=True,
            )

            if len(members) == 1 and members[0].id == image.id:
                # Already correctly marked standalone.
                # Return the existing group without creating another one.
                return self._to_bulk_upload_image_response(
                    image,
                    file_record,
                )

            raise HTTPException(
                status_code=409,
                detail="The existing standalone image group is invalid.",
            )

        # 4. Create a group only when the image is newly resolved
        #    or when SINGLE exists without a group ID.
        now = utc_now()

        try:
            image.image_group_id = generate_uuid()
            image.pairing_method = "MANUAL_SINGLE"
            image.pairing_status = "SINGLE"
            image.updated_at = now

            session.updated_at = now

            self.repository.update_bulk_upload_image(image)
            self.repository.update_bulk_upload_session(session)

            self.db.commit()

            self.db.refresh(image)
            self.db.refresh(file_record)

            return self._to_bulk_upload_image_response(
                image,
                file_record,
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to mark image standalone | "
                "session_id=%s | image_id=%s",
                session_id,
                image_id,
            )

            raise

    def tag_bulk_upload_image(
        self,
        session_id: UUID,
        image_id: UUID,
        inspection_id: UUID | None,
        current_user: User,
    ) -> BulkUploadImageFileResponse:

        session = self._get_reviewable_bulk_upload_session(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        image, file_record = self._get_review_image_with_file(
            session_id=session_id,
            image_id=image_id,
        )

        now = utc_now()

        try:
            # A None inspection_id means remove the current inspection tag.
            if inspection_id is not None:
                self._get_target_inspection_for_session(
                    session=session,
                    inspection_id=inspection_id,
                )

            image.inspection_id = inspection_id
            image.updated_at = now

            session.updated_at = now

            self.repository.update_bulk_upload_image(image)
            self.repository.update_bulk_upload_session(session)

            self.db.commit()
            self.db.refresh(image)
            self.db.refresh(file_record)

            return self._to_bulk_upload_image_response(
                image,
                file_record,
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to tag bulk upload image | "
                "session_id=%s | image_id=%s",
                session_id,
                image_id,
            )

            raise

    def bulk_tag_upload_images(
        self,
        session_id: UUID,
        image_ids: list[UUID],
        inspection_id: UUID | None,
        current_user: User,
    ) -> list[BulkUploadImageFileResponse]:

        session = self._get_reviewable_bulk_upload_session(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        # Reject duplicates rather than silently hiding a frontend error.
        if len(image_ids) != len(set(image_ids)):
            raise HTTPException(
                status_code=400,
                detail="Duplicate image IDs were supplied.",
            )

        images = self._get_review_images(
            session_id=session_id,
            image_ids=image_ids,
        )

        now = utc_now()

        try:
            # Validate target inspection once for the entire operation.
            if inspection_id is not None:
                self._get_target_inspection_for_session(
                    session=session,
                    inspection_id=inspection_id,
                )

            for image in images:
                image.inspection_id = inspection_id
                image.updated_at = now

            self.repository.update_bulk_upload_images(images)

            session.updated_at = now
            self.repository.update_bulk_upload_session(session)

            self.db.commit()

            # Return the updated records with their generic FileMaster data.
            rows = self.repository.get_bulk_upload_images_with_files(
                session_id=session_id,
            )

            rows_by_id = {
                image.id: (image, file_record)
                for image, file_record in rows
            }

            return [
                self._to_bulk_upload_image_response(
                    *rows_by_id[image_id]
                )
                for image_id in image_ids
            ]

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to bulk tag upload images | session_id=%s",
                session_id,
            )

            raise

    def validate_bulk_upload_session(
        self,
        session_id: UUID,
        current_user: User,
    ):
        session = self._get_reviewable_bulk_upload_session(
            session_id=session_id,
            current_user=current_user,
            for_update=False,
        )

        images = self.repository.get_bulk_upload_images(
            session.id,
            for_update=False,
        )

        validation, _, _ = self._validate_bulk_upload_images(
            session=session,
            images=images,
            for_update=False,
        )

        return validation

    def cancel_bulk_upload_session(
        self,
        session_id: UUID,
        current_user: User,
    ) -> BulkUploadSessionResponse:
        session = self._get_bulk_upload_session_for_user(
            session_id=session_id,
            current_user=current_user,
            for_update=True,
        )

        if session.status == "CANCELLED":
            return BulkUploadSessionResponse.model_validate(session)  # idempotent

        if session.status not in ("UPLOADING", "READY_FOR_REVIEW"):
            raise HTTPException(
                status_code=409,
                detail=f"A session in {session.status} status cannot be cancelled.",
            )

        now = utc_now()
        try:
            rows = self.repository.get_bulk_upload_images_with_files(session_id)

            images_to_update = []
            files_to_update = []

            for image, file_record in rows:
                # 1. Delete physical file from MinIO
                try:
                    minio_delete(file_record.storage_path)
                except Exception:
                    # Best effort: a storage failure must not block session cancellation
                    logger.exception(
                        "Failed to delete MinIO object during cancel | session_id=%s | image_id=%s | storage_path=%s",
                        session_id,
                        image.id,
                        file_record.storage_path,
                    )

                # 2. Reset pairing associations and soft-delete image metadata
                image.image_group_id = None
                image.pairing_status = "CANCELLED"
                image.is_deleted = True
                image.deleted_at = now
                image.updated_at = now
                images_to_update.append(image)

                # 3. Soft-delete central FileMaster metadata
                file_record.is_deleted = True
                file_record.deleted_at = now
                file_record.updated_at = now
                files_to_update.append(file_record)

            # 4. Explicitly persist and flush both image and file master tables
            if images_to_update:
                self.repository.update_bulk_upload_images(images_to_update)
            if files_to_update:
                self.db.add_all(files_to_update)
                self.db.flush()

            # 5. Mark session as cancelled
            session.status = "CANCELLED"
            session.updated_at = now
            self.repository.update_bulk_upload_session(session)

            self.db.commit()
            return BulkUploadSessionResponse.model_validate(session)

        except Exception:
            self.db.rollback()
            logger.exception("Failed to cancel bulk upload session | session_id=%s", session_id)
            raise