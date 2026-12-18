import json
import logging

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.common.utils import generate_uuid
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.permissions.repository import PermissionRepository
from app.modules.role_permissions.models import RolePermission
from app.modules.role_permissions.repository import RolePermissionRepository
from app.modules.roles.repository import RoleRepository
from app.modules.users.models import User

logger = logging.getLogger(__name__)


class RolePermissionService:

    # ---------------------------------------------------------
    # ASSIGN PERMISSIONS (bulk create)
    # ---------------------------------------------------------

    @staticmethod
    def assign_permissions(
        db: Session,
        role_id: UUID,
        permission_ids: list[UUID],
        assign_to_all_sub_roles: bool = False,
        current_user: User | None = None,
    ) -> list[RolePermission]:

        logger.info(
            "Assigning permissions to role | role_id=%s | "
            "permission_count=%s | user_id=%s",
            role_id,
            len(permission_ids),
            current_user.id if current_user else None,
        )

        # -----------------------------------------------------
        # VALIDATE ROLE
        # -----------------------------------------------------

        role = RoleRepository(db).get_by_id(role_id)

        if role is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Role not found",
            )

        # -----------------------------------------------------
        # DEDUPE + VALIDATE PERMISSIONS
        # -----------------------------------------------------

        unique_permission_ids = list(dict.fromkeys(permission_ids))

        for permission_id in unique_permission_ids:

            permission = PermissionRepository.get_by_id(
                db=db,
                permission_id=permission_id,
            )

            if permission is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Permission {permission_id} not found",
                )

        # Child permissions must be a subset of the parent; the parent is
        # a CEILING, never an implicit grant.
        from app.modules.roles.models import Role
        from sqlalchemy import select
        from app.modules.permissions.models import Permission
        if role.parent_id is not None:
            permitted = set(db.scalars(select(RolePermission.permission_id).where(RolePermission.role_id == role.parent_id)).all())
            if not set(unique_permission_ids).issubset(permitted):
                raise HTTPException(status_code=422, detail="Child permissions must be assigned to the parent first")
        if role.name.strip().upper() == "AUDITOR":
            from app.core.access import is_read_only_permission
            names = db.scalars(select(Permission.name).where(Permission.id.in_(unique_permission_ids))).all()
            if any(not is_read_only_permission(name) for name in names):
                raise HTTPException(status_code=422, detail="AUDITOR is read-only")
        if assign_to_all_sub_roles and (
            role.parent_id is not None or role.name.strip().upper() != "ADMIN"
        ):
            raise HTTPException(
                status_code=422,
                detail="Only the root ADMIN role can propagate permissions",
            )

        # -----------------------------------------------------
        # FIND EXISTING MAPPINGS
        # -----------------------------------------------------

        existing_mappings = RolePermissionRepository.get_by_role(
            db=db,
            role_id=role_id,
        )

        existing_permission_ids = {
            mapping.permission_id
            for mapping in existing_mappings
        }

        added_permission_ids = [
            permission_id
            for permission_id in unique_permission_ids
            if permission_id not in existing_permission_ids
        ]

        try:
            # -------------------------------------------------
            # STAGE NEW MAPPINGS
            # -------------------------------------------------

            created_mappings: list[RolePermission] = []

            for permission_id in added_permission_ids:

                role_permission = RolePermission(
                    id=generate_uuid(),
                    role_id=role_id,
                    permission_id=permission_id,
                )

                RolePermissionRepository.create(
                    db=db,
                    role_permission=role_permission,
                )

                created_mappings.append(role_permission)

            # Optional propagation, one transaction for parent + children.
            if assign_to_all_sub_roles and added_permission_ids:
                from app.core.access import is_read_only_permission
                child_roles = db.scalars(select(Role).where(Role.parent_id == role_id, Role.is_deleted.is_(False))).all()
                permission_by_id = {p.id: p.name.upper() for p in db.scalars(select(Permission).where(Permission.id.in_(added_permission_ids))).all()}
                for child in child_roles:
                    for pid in added_permission_ids:
                        name = permission_by_id[pid]
                        if child.name.upper().strip() == "AUDITOR" and not is_read_only_permission(name):
                            continue
                        if child.name.upper().strip() in ("AI_MODEL_OPERATOR", "AI MODEL OPERATOR") and name == "INSPECTIONS_ADMIN_REVIEW":
                            continue
                        if not RolePermissionRepository.get_by_role_and_permission(db, child.id, pid):
                            db.add(RolePermission(id=generate_uuid(), role_id=child.id, permission_id=pid))
                db.flush()

            # -------------------------------------------------
            # STAGE AUDIT LOG (only if something changed)
            # -------------------------------------------------

            if created_mappings:

                ApplicationLogService(db).save_log(
                    message=(
                        f"Permissions assigned to role '{role.name}' | "
                        f"count={len(created_mappings)}"
                    ),
                    user_name=(
                        current_user.email
                        if current_user
                        else None
                    ),
                    operation=OperationType.CREATE,
                    module="ROLE_PERMISSION_MANAGEMENT",
                    entity_type="ROLE_PERMISSION",
                    entity_id=role.id,
                    previous_value=None,
                    latest_value=json.dumps(
                        {
                            "role_id": str(role.id),
                            "role_name": role.name,
                            "added_permission_ids": [
                                str(pid)
                                for pid in added_permission_ids
                            ],
                        },
                        default=str,
                    ),
                    changes=None,
                )

            # -------------------------------------------------
            # SINGLE COMMIT — mappings + audit log atomic
            # -------------------------------------------------

            db.commit()

            for mapping in created_mappings:
                db.refresh(mapping)

        except Exception:
            db.rollback()
            logger.exception(
                "Failed to assign permissions | role_id=%s | user_id=%s",
                role_id,
                current_user.id if current_user else None,
            )
            raise

        logger.info(
            "Permissions assigned successfully | role_id=%s | added=%s",
            role_id,
            len(created_mappings),
        )

        return RolePermissionRepository.get_by_role(
            db=db,
            role_id=role_id,
        )

    # ---------------------------------------------------------
    # READ
    # ---------------------------------------------------------

    @staticmethod
    def get_role_permissions(
        db: Session,
        role_id: UUID,
    ):

        role = RoleRepository(db).get_by_id(role_id)

        if role is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Role not found",
            )

        return RolePermissionRepository.get_permissions_by_role(
            db=db,
            role_id=role_id,
        )

    # ---------------------------------------------------------
    # REMOVE PERMISSION
    # ---------------------------------------------------------

    @staticmethod
    def remove_permission(
        db: Session,
        role_id: UUID,
        permission_id: UUID,
        current_user: User | None = None,
    ) -> None:

        logger.info(
            "Removing permission from role | role_id=%s | "
            "permission_id=%s | user_id=%s",
            role_id,
            permission_id,
            current_user.id if current_user else None,
        )

        # -----------------------------------------------------
        # VALIDATE ROLE
        # -----------------------------------------------------

        role = RoleRepository(db).get_by_id(role_id)

        if role is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Role not found",
            )

        # -----------------------------------------------------
        # FIND MAPPING
        # -----------------------------------------------------

        mapping = RolePermissionRepository.get_by_role_and_permission(
            db=db,
            role_id=role_id,
            permission_id=permission_id,
        )

        if mapping is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Permission is not assigned to this role",
            )

        try:
            # -------------------------------------------------
            # STAGE DELETE
            # -------------------------------------------------

            RolePermissionRepository.delete(db=db, role_permission=mapping)
            # Removing a ceiling grant also removes it from children.
            from app.modules.roles.models import Role
            from sqlalchemy import select
            children = db.scalars(select(Role.id).where(Role.parent_id == role_id)).all()
            for child_id in children:
                child_mapping = RolePermissionRepository.get_by_role_and_permission(db, child_id, permission_id)
                if child_mapping:
                    RolePermissionRepository.delete(db, child_mapping)

            # -------------------------------------------------
            # STAGE AUDIT LOG
            # -------------------------------------------------

            ApplicationLogService(db).save_log(
                message=(
                    f"Permission removed from role '{role.name}' | "
                    f"permission_id={permission_id}"
                ),
                user_name=(
                    current_user.email
                    if current_user
                    else None
                ),
                operation=OperationType.DELETE,
                module="ROLE_PERMISSION_MANAGEMENT",
                entity_type="ROLE_PERMISSION",
                entity_id=role.id,
                previous_value=json.dumps(
                    {
                        "role_id": str(role.id),
                        "role_name": role.name,
                        "permission_id": str(permission_id),
                    },
                    default=str,
                ),
                latest_value=None,
                changes=None,
            )

            # -------------------------------------------------
            # SINGLE COMMIT — delete + audit log atomic
            # -------------------------------------------------

            db.commit()

        except Exception:
            db.rollback()
            logger.exception(
                "Failed to remove permission | role_id=%s | "
                "permission_id=%s | user_id=%s",
                role_id,
                permission_id,
                current_user.id if current_user else None,
            )
            raise

        logger.info(
            "Permission removed successfully | role_id=%s | permission_id=%s",
            role_id,
            permission_id,
        )