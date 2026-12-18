from uuid import UUID

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid
from app.models.base import Base


class RolePermission(Base):
    __tablename__ = "role_permissions"
    __table_args__ = (
        UniqueConstraint(
            "role_id",
            "permission_id",
            name="uq_role_permissions_role_permission",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        primary_key=True,
        default=generate_uuid,
    )

    role_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("roles.id"),
        nullable=False,
        index=True,
    )

    permission_id: Mapped[UUID] = mapped_column(
        UUIDBinary(),
        ForeignKey("permissions.id"),
        nullable=False,
        index=True,
    )
