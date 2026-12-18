from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid, utc_now
from app.models.base import Base


class ComponentType(Base):
    __tablename__ = "component_types"
    __table_args__ = (
        UniqueConstraint("application_type_id", "id", name="uq_component_app_id"),
        UniqueConstraint("application_type_id", "taxonomy_code", name="uq_component_app_code"),
        UniqueConstraint("application_type_id", "name_key", name="uq_component_app_name"),
        ForeignKeyConstraint(["application_type_id", "parent_component_id"],
                             ["component_types.application_type_id", "component_types.id"],
                             name="fk_component_parent_same_app", ondelete="RESTRICT"),
    )
    id: Mapped[UUID] = mapped_column(UUIDBinary(), primary_key=True, default=generate_uuid)
    application_type_id: Mapped[UUID] = mapped_column(UUIDBinary(), ForeignKey("common_config_options.id", ondelete="RESTRICT"), nullable=False)
    parent_component_id: Mapped[UUID | None] = mapped_column(UUIDBinary(), nullable=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    name_key: Mapped[str] = mapped_column(String(200), nullable=False)
    taxonomy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class ComponentAILabel(Base):
    __tablename__ = "component_ai_labels"
    __table_args__ = (
        UniqueConstraint("application_type_id", "label", name="uq_component_app_ai_label"),
        ForeignKeyConstraint(["application_type_id", "component_type_id"],
                             ["component_types.application_type_id", "component_types.id"],
                             name="fk_component_label_same_app", ondelete="RESTRICT"),
    )
    id: Mapped[UUID] = mapped_column(UUIDBinary(), primary_key=True, default=generate_uuid)
    application_type_id: Mapped[UUID] = mapped_column(UUIDBinary(), nullable=False)
    component_type_id: Mapped[UUID] = mapped_column(UUIDBinary(), nullable=False)
    label: Mapped[str] = mapped_column(String(150), nullable=False)
