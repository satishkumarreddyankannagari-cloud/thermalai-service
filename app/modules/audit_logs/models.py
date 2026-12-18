from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.core.database import Base


class ApplicationLog(Base):
    __tablename__ = "application_logs"

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
    )

    timestamp: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
    )

    message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    user_name: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    operation: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    module: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    entity_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    entity_id: Mapped[UUID | None] = mapped_column(
        UUIDBinary(),
        nullable=True,
    )

    previous_value: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    latest_value: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    changes: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
