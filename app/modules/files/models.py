
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column
from enum import Enum
from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class FileMaster(Base):
    __tablename__ = "file_master"

    __table_args__ = (
        Index(
            "ix_file_master_parent",
            "parent_type",
            "parent_id",
            "is_deleted",
        ),
        Index("ix_file_master_storage_path", "storage_path"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    parent_type: Mapped[str] = mapped_column(
        String(50), nullable=False
    )

    # Polymorphic reference to a ticket, asset, contract, or SLA.
    parent_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), nullable=True
    )

    capture_context: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    purpose: Mapped[str] = mapped_column(
        String(50), nullable=False
    )

    file_name: Mapped[str] = mapped_column(
        String(255), nullable=False
    )

    mime_type: Mapped[str | None] = mapped_column(
        String(150), nullable=True
    )

    file_size: Mapped[int] = mapped_column(
        BigInteger, nullable=False
    )

    bucket_name: Mapped[str] = mapped_column(
        String(255), nullable=False
    )

    # Stable MinIO object key, not a temporary download URL.
    storage_path: Mapped[str] = mapped_column(
        String(1000), nullable=False
    )

    # Canonical URL generated from the configured MinIO endpoint.
    storage_url: Mapped[str] = mapped_column(
        String(1500), nullable=False
    )

    uploaded_by: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )
    
    scan_status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="PENDING_SCAN",
        index=True,
    )

    scan_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    scan_error_code: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    scan_sha256: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )


    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False
    )

    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

class FileScanStatus(str, Enum):
    PENDING_SCAN = "PENDING_SCAN"
    SCANNING = "SCANNING"
    CLEAN = "CLEAN"
    INFECTED = "INFECTED"
    SCAN_FAILED = "SCAN_FAILED"
    QUARANTINED = "QUARANTINED"
