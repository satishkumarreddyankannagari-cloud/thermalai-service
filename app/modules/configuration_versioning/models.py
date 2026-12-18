from app.common.utils import utc_now
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class ConfigVersionHistory(Base):
    __tablename__ = "config_version_history"

    __table_args__ = (
        UniqueConstraint(
            "entity_type",
            "entity_id",
            "version_number",
            name="uq_config_version_history_entity_version",
        ),
        Index(
            "ix_config_version_history_entity_current",
            "entity_type",
            "entity_id",
            "is_current_version",
        ),
    )
    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )
    entity_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )
    entity_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        nullable=False,
    )
    version_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    is_current_version: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("0"),
    )
    operation: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )
    snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
    )
    changes: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    changed_by_user_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        nullable=True,
    )
    changed_by_user_name: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )
    changed_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utc_now,
    )