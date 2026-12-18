from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.permissions.models import Permission
from app.modules.role_permissions.models import RolePermission


class RolePermissionRepository:

    @staticmethod
    def create(
        db: Session,
        role_permission: RolePermission,
    ) -> RolePermission:
        db.add(role_permission)
        db.flush()          
        return role_permission

    @staticmethod
    def get_by_role_and_permission(
        db: Session,
        role_id: UUID,
        permission_id: UUID,
    ) -> RolePermission | None:
        statement = select(RolePermission).where(
            RolePermission.role_id == role_id,
            RolePermission.permission_id == permission_id,
        )
        return db.scalar(statement)

    @staticmethod
    def get_by_role(
        db: Session,
        role_id: UUID,
    ) -> list[RolePermission]:
        statement = (
            select(RolePermission)
            .where(RolePermission.role_id == role_id)
            .order_by(RolePermission.permission_id)
        )
        return list(db.scalars(statement).all())

    @staticmethod
    def get_permissions_by_role(
        db: Session,
        role_id: UUID,
    ) -> list[Permission]:
        statement = (
            select(Permission)
            .join(
                RolePermission,
                RolePermission.permission_id == Permission.id,
            )
            .where(
                RolePermission.role_id == role_id,
                Permission.is_deleted.is_(False),
            )
            .order_by(Permission.name)
        )
        return list(db.scalars(statement).all())

    @staticmethod
    def delete(
        db: Session,
        role_permission: RolePermission,
    ) -> None:
        db.delete(role_permission)
        db.flush()         

    @staticmethod
    def delete_by_role(
        db: Session,
        role_id: UUID,
    ) -> None:
        statement = select(RolePermission).where(
            RolePermission.role_id == role_id
        )
        mappings = db.scalars(statement).all()
        for mapping in mappings:
            db.delete(mapping)
        db.flush()          