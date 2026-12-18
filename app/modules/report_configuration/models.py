
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class ReportTemplate(Base):
    __tablename__ = "report_templates"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    customer_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("clients.id"),
        nullable=True,
        index=True,
    )

    name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    logo_url: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )

    primary_color: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

    secondary_color: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
    )

    header_text: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    footer_text: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    standard_clauses: Mapped[list[Any] | dict[str, Any] | None] = (
        mapped_column(
            JSON,
            nullable=True,
        )
    )

    recommendation_library: Mapped[list[Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    disclaimer: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    # ── Size controls (all optional — backend defaults applied if None) ────────
    # Logo dimensions in pixels
    logo_width: Mapped[int | None] = mapped_column(
        Integer, nullable=True,
    )
    logo_height: Mapped[int | None] = mapped_column(
        Integer, nullable=True,
    )
    # Font sizes in points (pt) — same unit reportlab uses
    header_font_size: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    footer_font_size: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    title_font_size: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )
    body_font_size: Mapped[float | None] = mapped_column(
        Float, nullable=True,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    is_deleted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    created_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )

    updated_by: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        ForeignKey("users.id"),
        nullable=True,
    )
