from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.utils import generate_uuid
from app.common.types import UUIDBinary
from app.models.base import Base


class UploadPolicy(Base):
    __tablename__ = "upload_policies"
    __table_args__ = (
        UniqueConstraint("category_key", name="uq_upload_policies_category_key"),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(), primary_key=True, default=generate_uuid
    )
    category_key: Mapped[str] = mapped_column(String(50), nullable=False)
    max_size_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    allowed_extensions: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    allowed_mime_types: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    created_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
    updated_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
