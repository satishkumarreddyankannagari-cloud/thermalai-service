from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.models.base import Base


class SearchOutbox(Base):
    """One row per saved customer/site/asset/ticket waiting to reach OpenSearch.

    Rows are written in the same transaction as the change (see listeners.py),
    so a change is never lost even when OpenSearch is down. The search worker
    deletes a row once the index reflects it.
    """

    __tablename__ = "search_outbox"
    __table_args__ = (Index("ix_search_outbox_attempts_id", "attempts", "id"),)

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(UUIDBinary(), nullable=False)
    # A renamed or deleted customer/site also refreshes the documents below it,
    # because those documents carry the customer and site names.
    cascade: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
