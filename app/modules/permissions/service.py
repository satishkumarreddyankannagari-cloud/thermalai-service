import json
import logging

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.common.utils import generate_uuid, now_in_timezone, normalize_name
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import (
    calculate_changes,
    model_to_audit_dict,
)
from app.modules.permissions.catalog import group_permissions
from app.modules.permissions.models import Permission
from app.modules.permissions.repository import PermissionRepository
from app.modules.permissions.schemas import (
    PermissionCreate,
    PermissionUpdate,
)
from app.modules.users.models import User

logger = logging.getLogger(__name__)


class PermissionService:

    # ---------------------------------------------------------
    # CREATE
    # ---------------------------------------------------------

    @staticmethod
    def create_permission(
        db: Session,
        data: PermissionCreate,
        current_user: User | None = None,
    ) -> Permission:

        logger.info(
            "Creating permission | name=%s | user_id=%s",
            data.name,
            current_user.id if current_user else None,
        )

        name = normalize_name(data.name)

        existing_permission = PermissionRepository.get_by_name(
            db=db,
            name=name,
            include_deleted=True,
        )

        if existing_permission is not None:
            if existing_permission.is_deleted:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "Permission already exists but is deleted. "
                        "Restore the existing permission instead."
                    ),
                )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Permission already exists",
            )

        now = now_in_timezone(
            current_user.timezone if current_user else None
        )

        permission = Permission(
            id=generate_uuid(),
            name=name,
            description=data.description,
            created_at=now,
            updated_at=now,
            is_deleted=False,
            deleted_at=None,
        )

        try:
            # -------------------------------------------------
            # STAGE PERMISSION
            # -------------------------------------------------

            PermissionRepository.create(db=db, permission=permission)

            # -------------------------------------------------
            # STAGE AUDIT LOG
            # -------------------------------------------------

            ApplicationLogService(db).save_log(
                message=f"Permission created successfully: {permission.name}",
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="PERMISSION_MANAGEMENT",
                entity_type="PERMISSION",
                entity_id=permission.id,
                previous_value=None,
                latest_value=json.dumps(
                    model_to_audit_dict(permission),
                    default=str,
                ),
                changes=None,
            )

            # -------------------------------------------------
            # SINGLE COMMIT — permission + audit log atomic
            # -------------------------------------------------

            db.commit()
            db.refresh(permission)

        except Exception:
            db.rollback()
            logger.exception(
                "Failed to create permission | name=%s | user_id=%s",
                data.name,
                current_user.id if current_user else None,
            )
            raise

        logger.info(
            "Permission created successfully | permission_id=%s",
            permission.id,
        )

        return permission

    # ---------------------------------------------------------
    # READ
    # ---------------------------------------------------------

    @staticmethod
    def get_permission(
        db: Session,
        permission_id: UUID,
    ) -> Permission:

        permission = PermissionRepository.get_by_id(
            db=db,
            permission_id=permission_id,
        )

        if permission is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Permission not found",
            )

        return permission

    @staticmethod
    def get_permissions(
        db: Session,
        search: str | None = None,
    ) -> list[Permission]:
        return PermissionRepository.get_all(
            db=db,
            search=search,
        )

    @staticmethod
    def get_permission_modules(
        db: Session,
        search: str | None = None,
    ) -> dict:
        permissions = PermissionRepository.get_all(
            db=db,
            search=search,
        )
        return {"modules": group_permissions(permissions)}

    # ---------------------------------------------------------
    # UPDATE
    # ---------------------------------------------------------

    @staticmethod
    def update_permission(
        db: Session,
        permission_id: UUID,
        data: PermissionUpdate,
        current_user: User | None = None,
    ) -> Permission:

        logger.info(
            "Updating permission | permission_id=%s | user_id=%s",
            permission_id,
            current_user.id if current_user else None,
        )

        permission = PermissionRepository.get_by_id(
            db=db,
            permission_id=permission_id,
        )

        if permission is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Permission not found",
            )

        # -----------------------------------------------------
        # CAPTURE PREVIOUS VALUE BEFORE ANY MODIFICATION
        # -----------------------------------------------------

        previous_value = model_to_audit_dict(permission)

        # -----------------------------------------------------
        # DUPLICATE NAME CHECK
        # -----------------------------------------------------

        if data.name is not None:

            name = normalize_name(data.name)

            existing_permission = PermissionRepository.get_by_name(
                db=db,
                name=name,
                include_deleted=True,
            )

            if (
                existing_permission is not None
                and existing_permission.id != permission.id
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Permission name already exists",
                )

            permission.name = name

        if data.description is not None:
            permission.description = data.description

        permission.updated_at = now_in_timezone(
            current_user.timezone if current_user else None
        )

        try:
            # -------------------------------------------------
            # STAGE UPDATE
            # -------------------------------------------------

            PermissionRepository.update(db=db, permission=permission)

            # -------------------------------------------------
            # CAPTURE LATEST + COMPUTE CHANGES
            # -------------------------------------------------

            latest_value = model_to_audit_dict(permission)

            changes = calculate_changes(
                json.dumps(previous_value, default=str),
                json.dumps(latest_value, default=str),
            )

            # -------------------------------------------------
            # STAGE AUDIT LOG
            # -------------------------------------------------

            ApplicationLogService(db).save_log(
                message=f"Permission updated successfully: {permission.name}",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="PERMISSION_MANAGEMENT",
                entity_type="PERMISSION",
                entity_id=permission.id,
                previous_value=json.dumps(previous_value, default=str),
                latest_value=json.dumps(latest_value, default=str),
                changes=changes,      # ✅ dict — save_log serializes it
            )

            # -------------------------------------------------
            # SINGLE COMMIT — permission + audit log atomic
            # -------------------------------------------------

            db.commit()
            db.refresh(permission)

        except Exception:
            db.rollback()
            logger.exception(
                "Failed to update permission | permission_id=%s | user_id=%s",
                permission_id,
                current_user.id if current_user else None,
            )
            raise

        logger.info(
            "Permission updated successfully | permission_id=%s",
            permission.id,
        )

        return permission

    # ---------------------------------------------------------
    # DELETE
    # ---------------------------------------------------------

    @staticmethod
    def delete_permission(
        db: Session,
        permission_id: UUID,
        current_user: User | None = None,
    ) -> Permission:

        logger.info(
            "Deleting permission | permission_id=%s | user_id=%s",
            permission_id,
            current_user.id if current_user else None,
        )

        permission = PermissionRepository.get_by_id(
            db=db,
            permission_id=permission_id,
        )

        if permission is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Permission not found",
            )

        # -----------------------------------------------------
        # CAPTURE PREVIOUS VALUE BEFORE ANY MODIFICATION
        # -----------------------------------------------------

        previous_value = model_to_audit_dict(permission)

        try:
            # -------------------------------------------------
            # STAGE SOFT DELETE
            # -------------------------------------------------

            PermissionRepository.delete(db=db, permission=permission)

            # -------------------------------------------------
            # CAPTURE LATEST + COMPUTE CHANGES
            # -------------------------------------------------

            latest_value = model_to_audit_dict(permission)

            changes = calculate_changes(
                json.dumps(previous_value, default=str),
                json.dumps(latest_value, default=str),
            )

            # -------------------------------------------------
            # STAGE AUDIT LOG
            # -------------------------------------------------

            ApplicationLogService(db).save_log(
                message=f"Permission deleted successfully: {permission.name}",
                user_name=current_user.email if current_user else None,
                operation=OperationType.DELETE,
                module="PERMISSION_MANAGEMENT",
                entity_type="PERMISSION",
                entity_id=permission.id,
                previous_value=json.dumps(previous_value, default=str),
                latest_value=json.dumps(latest_value, default=str),
                changes=changes,
            )

            # -------------------------------------------------
            # SINGLE COMMIT — soft delete + audit log atomic
            # -------------------------------------------------

            db.commit()
            db.refresh(permission)

        except Exception:
            db.rollback()
            logger.exception(
                "Failed to delete permission | permission_id=%s | user_id=%s",
                permission_id,
                current_user.id if current_user else None,
            )
            raise

        logger.info(
            "Permission deleted successfully | permission_id=%s",
            permission.id,
        )

        return permission