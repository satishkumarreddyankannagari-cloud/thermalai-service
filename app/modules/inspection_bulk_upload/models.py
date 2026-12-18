from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.utils import generate_uuid, utc_now
from app.core.database import Base
from app.common.types import UUIDBinary


class InspectionBulkUploadSession(Base):
    """
    Maintains one ticket-level bulk upload operation.

    FileMaster records are initially associated with
    this session and are assigned to inspections
    after confirmation.
    """

    __tablename__ = "inspection_bulk_upload_sessions"

    __table_args__ = (
        Index(
            "ix_inspection_bulk_upload_sessions_ticket_status",
            "ticket_id",
            "status",
            "is_deleted",
        ),
        Index(
            "ix_inspection_bulk_upload_sessions_uploader_created",
            "uploaded_by",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    ticket_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("tickets.id"),
        nullable=False,
    )

    uploaded_by: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
    )

    # UPLOADING, PROCESSING,
    # READY_FOR_REVIEW, CONFIRMED, CANCELLED
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="UPLOADING",
        server_default=text("'UPLOADING'"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    confirmed_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )

    is_deleted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("0"),
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )


class InspectionBulkUploadImage(Base):
    """
    Maintains inspection-specific metadata for one
    physically uploaded image.

    Two image records sharing image_group_id represent
    a current thermal/optical pair.

    A standalone image has its own group ID.

    Initial pairing information is preserved when
    an engineer manually splits or re-pairs images.
    """

    __tablename__ = "inspection_bulk_upload_images"

    __table_args__ = (
        UniqueConstraint(
            "file_id",
            name="uq_inspection_bulk_upload_images_file_id",
        ),
        Index(
            "ix_inspection_bulk_upload_images_session_status",
            "upload_session_id",
            "pairing_status",
            "is_deleted",
        ),
        Index(
            "ix_inspection_bulk_upload_images_session_group",
            "upload_session_id",
            "image_group_id",
        ),
        Index(
            "ix_inspection_bulk_upload_images_inspection_type",
            "inspection_id",
            "image_type",
            "is_deleted",
        ),
        Index(
            "ix_inspection_bulk_upload_images_session_capture",
            "upload_session_id",
            "captured_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    file_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("file_master.id"),
        nullable=False,
    )

    upload_session_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("inspection_bulk_upload_sessions.id"),
        nullable=False,
    )

    # Assigned after engineer selects the destination inspection.
    inspection_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("inspections.id"),
        nullable=True,
    )

    # flir, optical, unknown
    image_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="unknown",
        server_default=text("'unknown'"),
    )

    # Original capture timestamp.
    # Naive datetime: EXIF samples have no timezone offset.
    captured_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    # DateTimeOriginal / DateTimeDigitized / DateTime
    timestamp_source: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
    )

    # Extracted filename sequence information.
    sequence_prefix: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    sequence_number: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )

    # Camera metadata used for classification
    # and compatibility checks.
    camera_make: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    camera_model: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    # Image dimensions used by the FLIR C2 profile.
    width: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    height: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    # filename_token, flir_c2_resolution_profile,
    # manual, etc.
    classification_source: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    # Current grouping.
    # Both images in a pair share this UUID.
    # A standalone image has its own UUID.
    image_group_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        nullable=True,
    )

    # TIMESTAMP / FILENAME_SEQUENCE / MANUAL
    pairing_method: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
    )

    # Preserve original automatic pairing.
    initial_image_group_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        nullable=True,
    )

    initial_pairing_method: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
    )

    # AUTO_MATCHED, MANUAL_MATCHED,
    # UNMATCHED, AMBIGUOUS, SINGLE, EXCLUDED
    pairing_status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="UNMATCHED",
        server_default=text("'UNMATCHED'"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
    )

    is_deleted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("0"),
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )
