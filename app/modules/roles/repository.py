from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.roles.models import Role
from app.modules.roles.schemas import RoleDropDownResponse
from app.modules.users.models import User


class RoleRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, role_id: UUID) -> Role | None:
        statement = select(Role).where(
            Role.id == role_id,
            Role.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_by_name(
        self,
        name: str,
        exclude_role_id: UUID | None = None,
    ) -> Role | None:
        # Names are stored in normalized form, but this comparison also
        # handles legacy case/space/underscore variations.
        normalized_name = name.strip().replace("_", " ").casefold()
        comparable_db_name = func.lower(
            func.replace(func.trim(Role.name), "_", " ")
        )

        conditions = [
            comparable_db_name == normalized_name,
            Role.is_deleted.is_(False),
        ]
        if exclude_role_id is not None:
            conditions.append(Role.id != exclude_role_id)

        statement = select(Role).where(*conditions).limit(1)
        return self.db.scalar(statement)

    def get_all(self) -> list[Role]:
        statement = select(Role).where(Role.is_deleted.is_(False))
        return list(self.db.scalars(statement).all())

    def get_dropdown_roles(self) -> list[RoleDropDownResponse]:
        statement = select(Role.id, Role.name, Role.parent_id).where(
            Role.is_deleted.is_(False)
        )
        rows = self.db.execute(statement).all()
        return [
            RoleDropDownResponse(id=row.id, name=row.name, parent_id=row.parent_id)
            for row in rows
        ]

    def has_users(self, role_id: UUID) -> bool:
        statement = select(User.id).where(
            User.role_id == role_id,
            User.is_deleted.is_(False),
        ).limit(1)
        return self.db.scalar(statement) is not None

    def create(self, role: Role) -> Role:
        self.db.add(role)
        self.db.flush()
        self.db.refresh(role)
        return role

    def update(self, role: Role) -> Role:
        self.db.flush()
        self.db.refresh(role)
        return role

    def delete(self, role: Role) -> Role:
        self.db.flush()
        self.db.refresh(role)
        return role

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()