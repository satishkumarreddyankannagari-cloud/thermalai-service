from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, select, or_
from sqlalchemy.orm import Session


from app.modules.permissions.models import Permission


class PermissionRepository:

    @staticmethod
    def create(
        db: Session,
        permission: Permission,
    ) -> Permission:
        db.add(permission)
        db.flush()          
        return permission

    @staticmethod
    def get_by_id(
        db: Session,
        permission_id: UUID,
    ) -> Permission | None:
        statement = select(Permission).where(
            Permission.id == permission_id,
            Permission.is_deleted.is_(False),
        )
        return db.scalar(statement)

    @staticmethod
    def get_by_name(
        db: Session,
        name: str,
        include_deleted: bool = False,
    ) -> Permission | None:
        statement = select(Permission).where(
            func.lower(Permission.name) == name.lower()
        )
        if not include_deleted:
            statement = statement.where(
                Permission.is_deleted.is_(False)
            )
        return db.scalar(statement)

    @staticmethod
    def get_all(
        db: Session,
        search: str | None = None,
    ) -> list[Permission]:
        statement = select(Permission).where(
            Permission.is_deleted.is_(False)
        )

        if search and search.strip():
            search_term = f"%{search.strip().lower()}%"

            statement = statement.where(
                or_(
                    func.lower(Permission.name).like(search_term),
                    func.lower(Permission.description).like(search_term),
                )
            )

        statement = statement.order_by(Permission.name)

        return list(db.scalars(statement).all())

    @staticmethod
    def update(
        db: Session,
        permission: Permission,
    ) -> Permission:
        db.flush()          
        return permission

    @staticmethod
    def delete(
        db: Session,
        permission: Permission,
    ) -> Permission:
        permission.is_deleted = True
        permission.deleted_at = datetime.now(timezone.utc)
        db.flush()          
        return permission

    @staticmethod
    def get_by_role_id(
        db: Session,
        role_id: UUID,
    ) -> list[Permission]:
        from app.modules.role_permissions.models import RolePermission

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