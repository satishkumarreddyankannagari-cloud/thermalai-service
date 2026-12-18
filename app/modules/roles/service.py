import json
from uuid import UUID
from fastapi import HTTPException

from sqlalchemy.orm import Session

from app.common.utils import (
    generate_uuid,
    now_in_timezone,
    validate_and_normalize_role_name,
)
from app.core.exceptions import (
    DuplicateRoleException,
    RoleNotFoundException,
)
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import calculate_changes, model_to_audit_dict
from app.modules.roles.models import Role
from app.modules.roles.repository import RoleRepository
from app.modules.roles.schemas import RoleDropDownResponse
from app.modules.users.models import User


class RoleService:
    def __init__(self, db: Session, audit_service: ApplicationLogService):
        self.repository = RoleRepository(db)
        self.audit_service = audit_service

    def _validate_parent(self, parent_id: UUID | None, role_id: UUID | None = None):
        if parent_id is None:
            return
        parent = self.repository.get_by_id(parent_id)
        if parent is None or parent.parent_id is not None or parent.name.upper().strip() != "ADMIN":
            raise HTTPException(status_code=422, detail="Parent must be the active root ADMIN role")
        if parent_id == role_id:
            raise HTTPException(status_code=422, detail="Role cannot parent itself")

    def create_role(
        self,
        name: str,
        description: str,
        parent_id: UUID | None = None,
        current_user: User | None = None,
    ) -> Role:
        name = validate_and_normalize_role_name(name)
        if name == "SUPER_ADMIN":
            raise HTTPException(status_code=422, detail="SUPER_ADMIN is retired; use ADMIN")
        self._validate_parent(parent_id)
        if self.repository.get_by_name(name):
            raise DuplicateRoleException("Role already exists")

        now = now_in_timezone(
            current_user.timezone if current_user else None
        )
        role = Role(
            id=generate_uuid(),
            name=name,
            description=description,
            parent_id=parent_id,
            created_at=now,
            updated_at=now,
            is_deleted=False,
            deleted_at=None,
        )

        try:
            created = self.repository.create(role)
            self.audit_service.save_log(
                message=f"Role {created.name} created successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="ROLE_MANAGEMENT",
                entity_type="ROLE",
                entity_id=created.id,
                previous_value=None,
                latest_value=json.dumps(
                    model_to_audit_dict(created),
                    default=str,
                ),
                changes=None,
            )
            self.repository.commit()
            return created
        except Exception:
            self.repository.rollback()
            raise

    def get_role(self, role_id: UUID) -> Role:
        role = self.repository.get_by_id(role_id)
        if role is None:
            raise RoleNotFoundException("Role not found")
        return role

    def get_roles(self) -> list[Role]:
        return self.repository.get_all()

    def get_all_roles(self) -> list[RoleDropDownResponse]:
        return self.repository.get_dropdown_roles()

    def update_role(
        self,
        role_id: UUID,
        name: str,
        description: str,
        parent_id: UUID | None = None,
        parent_supplied: bool = False,
        current_user: User | None = None,
    ) -> Role:
        role = self.repository.get_by_id(role_id)
        if role is None:
            raise RoleNotFoundException("Role not found")

        name = validate_and_normalize_role_name(name)
        if name == "SUPER_ADMIN":
            raise HTTPException(status_code=422, detail="SUPER_ADMIN is retired; use ADMIN")
        
        # Prevent renaming the root ADMIN role.
        if (
            role.parent_id is None
            and role.name.strip().upper() == "ADMIN"
            and name != "ADMIN"
        ):
            raise HTTPException(
                status_code=409,
                detail="Root ADMIN role cannot be renamed",
            )
        target_parent = parent_id if parent_supplied else role.parent_id
        if parent_supplied:
            if role.parent_id is None and target_parent is not None:
                raise HTTPException(status_code=409, detail="Cannot turn a root login role into a sub-role")
            if role.parent_id is not None and target_parent is None:
                raise HTTPException(status_code=409, detail="Cannot promote a sub-role to a new login type")
            self._validate_parent(target_parent, role.id)
            from app.modules.role_permissions.models import RolePermission
            from sqlalchemy import select
            if self.repository.db.scalar(select(Role.id).where(Role.parent_id == role.id, Role.is_deleted.is_(False)).limit(1)) is not None and target_parent != role.parent_id:
                raise HTTPException(status_code=409, detail="Cannot re-parent a role that has children")
            if target_parent is not None:
                own_ids = set(self.repository.db.scalars(select(RolePermission.permission_id).where(RolePermission.role_id == role.id)).all())
                parent_ids = set(self.repository.db.scalars(select(RolePermission.permission_id).where(RolePermission.role_id == target_parent)).all())
                if not own_ids.issubset(parent_ids):
                    raise HTTPException(status_code=409, detail="Remove permissions outside the new parent ceiling first")
        if role.name != name and self.repository.db.query(Role.id).filter(Role.parent_id == role.id, Role.is_deleted.is_(False)).first():
            raise HTTPException(status_code=409, detail="Cannot rename a role with child roles")
        name_changed = role.name != name
        description_changed = role.description != description
        if not name_changed and not description_changed and target_parent == role.parent_id:
            raise DuplicateRoleException("Role already exists")

        if name_changed and self.repository.get_by_name(
            name,
            exclude_role_id=role.id,
        ):
            raise DuplicateRoleException("Role already exists")

        previous_value = json.dumps(
            model_to_audit_dict(role),
            default=str,
        )
        now = now_in_timezone(
            current_user.timezone if current_user else None
        )

        try:
            role.name = name
            role.description = description
            role.parent_id = target_parent
            role.updated_at = now

            updated = self.repository.update(role)
            latest_value = json.dumps(
                model_to_audit_dict(updated),
                default=str,
            )
            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Role {updated.name} updated successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="ROLE_MANAGEMENT",
                entity_type="ROLE",
                entity_id=updated.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )
            self.repository.commit()
            return updated
        except Exception:
            self.repository.rollback()
            raise

    def delete_role(
        self,
        role_id: UUID,
        current_user: User | None = None,
    ) -> Role:
        role = self.repository.get_by_id(role_id)
        if role is None:
            raise RoleNotFoundException("Role not found")

        if role.parent_id is None and role.name.upper() in ("ADMIN", "PARTNER", "CUSTOMER", "SITE_ENGINEER", "SUPER_ADMIN"):
            raise HTTPException(status_code=409, detail="System login role cannot be deleted")
        if self.repository.db.query(Role.id).filter(Role.parent_id == role_id, Role.is_deleted.is_(False)).first():
            raise HTTPException(status_code=409, detail="Cannot delete a parent role with active child roles")

        if self.repository.has_users(role_id):
            raise DuplicateRoleException(
                "Role cannot be deleted because users are assigned to it"
            )

        previous_value = json.dumps(
            model_to_audit_dict(role),
            default=str,
        )
        original_name = role.name
        now = now_in_timezone(
            current_user.timezone if current_user else None
        )

        try:
            role.name = f"{original_name}_DELETED_{now}"
            role.is_deleted = True
            role.deleted_at = now
            role.updated_at = now

            deleted = self.repository.delete(role)
            self.audit_service.save_log(
                message=f"Role {original_name} deleted successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.DELETE,
                module="ROLE_MANAGEMENT",
                entity_type="ROLE",
                entity_id=role.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )
            self.repository.commit()
            return deleted
        except Exception:
            self.repository.rollback()
            raise
