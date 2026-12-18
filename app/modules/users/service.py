import json
import logging
import secrets
from datetime import timedelta
from urllib.parse import quote
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.postal_codes import validate_postal_code
from app.common.utils import generate_uuid, normalize_name, utc_now
from app.core.access import (
    allowed_client_ids,
    allowed_site_ids,
    assigned_permissions,
    can_manage_team,
    has_full_client_scope,
    is_read_only_permission,
    is_root_admin,
)
from app.core.config import settings
from app.core.exceptions import (
    AdminRoleAssignmentException,
    AppException,
    ClientNotFoundException,
    DuplicateUserException,
    RoleNotFoundException,
    SiteNotFoundException,
    UserNotFoundException,
)
from app.core.security import (
    generate_invitation_token,
    hash_invitation_token,
    hash_password,
)
from app.modules.assets.repository import AssetRepository
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import calculate_changes, model_to_audit_dict
from app.modules.auth.models import (
    RefreshToken,
    UserInvitation,
    UserSession,
)
from app.modules.clients.repository import ClientRepository
from app.modules.competencies.models import UserProfessionalProfile
from app.modules.email_notifications.service import EmailService
from app.modules.email_notifications.templates import (
    user_invitation_template,
)
from app.modules.permissions.models import Permission
from app.modules.permissions.repository import PermissionRepository
from app.modules.role_permissions.models import RolePermission
from app.modules.roles.models import Role
from app.modules.roles.repository import RoleRepository
from app.modules.sites.repository import SiteRepository
from app.modules.users.access_scopes import UserAccessScope
from app.modules.users.models import User
from app.modules.users.permission_grants import UserPermissionGrant
from app.modules.users.repository import UserRepository
from app.modules.users.schemas import (
    UserCreate,
    UserEntitlementsResponse,
    UserUpdate,
)

logger = logging.getLogger("thermalai")


class UserService:
    def __init__(self, db: Session):
        self.db = db
        self.user_repository = UserRepository(db)
        self.role_repository = RoleRepository(db)
        self.client_repository = ClientRepository(db)
        self.site_repository = SiteRepository(db)
        self.asset_repository = AssetRepository(db)
        self.audit_service = ApplicationLogService(db)

    def _get_assignable_role(
        self,
        role_id: UUID,
        allow_admin: bool = False,
    ):
        role = self.role_repository.get_by_id(role_id)

        if role is None or role.is_deleted:
            raise RoleNotFoundException()

        role_name = role.name.strip().upper()

        if role_name == "ADMIN" and not allow_admin:
            raise AdminRoleAssignmentException()

        return role

    def _validate_customer_assignment(
        self,
        client_id: UUID | None,
        site_id: UUID | None,
    ):
        if client_id is None:
            raise ClientNotFoundException("client_id is required for CUSTOMER users.")
        if site_id is None:
            raise SiteNotFoundException("site_id is required for CUSTOMER users.")
        client = self.client_repository.get_by_id(client_id)
        if client is None:
            logger.info(
                "Client not found | client_id=%s",
                client_id,
            )
            raise ClientNotFoundException()
        site = self.site_repository.get_by_id(site_id)
        if site is None:
            logger.info(
                "Site not found | site_id=%s",
                site_id,
            )
            raise SiteNotFoundException()
        if site.client_id != client_id:
            logger.info(
                "Site does not belong to client | site_id=%s | client_id=%s",
                site_id,
                client_id,
            )
            raise SiteNotFoundException(
                f"Site '{site_id}' does not belong to client '{client_id}'."
            )
        return (
            client,
            site,
        )

    def _set_scope_grants(
        self, user: User, grants, role: Role, scope_mode: str | None = None
    ):
        """Validate and replace this user's client/site access assignments.

        Every role may optionally receive multiple client/site grants.
        ALL mode with no grants means unrestricted (subject to role permissions).
        RESTRICTED mode uses explicit scopes or preserved legacy assignments.
        Legacy single-client/site columns remain for existing integrations.
        """
        unique = {(g.client_id, g.site_id) for g in grants}
        if len(unique) != len(grants):
            raise AppException(
                message="Duplicate client/site assignment", status_code=422
            )

        # Prevent contradictory full-client and site-specific grants.
        all_site_clients = {
            client_id for client_id, site_id in unique if site_id is None
        }

        if any(
            client_id in all_site_clients and site_id is not None
            for client_id, site_id in unique
        ):
            raise AppException(
                message=(
                    "Choose either All sites or specific sites for a client, not both."
                ),
                status_code=422,
            )

        if scope_mode not in (None, "ALL", "RESTRICTED"):
            raise AppException(message="Invalid data scope mode", status_code=422)
        if scope_mode == "ALL" and unique:
            raise AppException(
                message="ALL scope cannot include client/site grants", status_code=422
            )

        # Parent relationships are validated in role management.

        for client_id, site_id in unique:
            client = self.client_repository.get_by_id(client_id)
            if client is None:
                raise ClientNotFoundException()
            if site_id is not None:
                site = self.site_repository.get_by_id(site_id)
                if site is None or site.client_id != client_id:
                    raise SiteNotFoundException("Site does not belong to client")

        self.db.query(UserAccessScope).filter(
            UserAccessScope.user_id == user.id
        ).delete(synchronize_session=False)
        for client_id, site_id in sorted(
            unique, key=lambda row: (str(row[0]), str(row[1]))
        ):
            self.db.add(
                UserAccessScope(
                    id=generate_uuid(),
                    user_id=user.id,
                    client_id=client_id,
                    site_id=site_id,
                )
            )

        # Keep old CUSTOMER single-client fields where representable.
        # Multiple clients live only in user_access_scopes.
        client_ids = {client_id for client_id, _ in unique}
        if role.name.strip().upper() == "CUSTOMER" and len(client_ids) == 1:
            user.client_id = next(iter(client_ids))
            user.site_id = next(iter(unique))[1] if len(unique) == 1 else None
            site = (
                self.site_repository.get_by_id(user.site_id) if user.site_id else None
            )
            user.site_name = site.name if site else None
        else:
            user.client_id = None
            user.site_id = None
            user.site_name = None
        if scope_mode is not None:
            user.data_scope_mode = scope_mode
        elif unique:
            user.data_scope_mode = "RESTRICTED"
        self.db.flush()

    def _can_delegate(self, actor: User) -> bool:
        """Permission-driven one-level delegation for eligible ADMIN child roles."""
        return can_manage_team(self.db, actor)

    def _can_view_own_team(self, actor: User) -> bool:
        return self._can_delegate(actor)

    def _assert_manage_user(self, target: User, actor: User) -> None:
        if is_root_admin(self.db, actor):
            return
        if (
            not self._can_delegate(actor)
            or target.created_by != actor.id
            or not target.delegated_permissions_enabled
        ):
            raise AppException(message="User is not part of your team", status_code=403)
        if target.id == actor.id:
            raise AppException(
                message="Cannot manage your own delegated account", status_code=403
            )

    def _assert_delegable_role(self, role: Role) -> None:
        if role.is_deleted or role.name.strip().upper() in ("ADMIN", "SUPER_ADMIN"):
            raise AppException(message="This role cannot be delegated", status_code=403)
        # Root login roles have no automatic management privileges on delegates.

    def _role_permission_names(self, role: Role) -> set[str]:
        """Live permission names on a role, capped by its parent role."""
        rows = self.db.execute(
            select(Permission.name)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .where(RolePermission.role_id == role.id, Permission.is_deleted.is_(False))
        ).all()
        names = {normalize_name(row[0]) for row in rows}
        if role.parent_id:
            parent_names = {
                normalize_name(name)
                for name in self.db.scalars(
                    select(Permission.name)
                    .join(RolePermission, RolePermission.permission_id == Permission.id)
                    .where(
                        RolePermission.role_id == role.parent_id,
                        Permission.is_deleted.is_(False),
                    )
                ).all()
            }
            names &= parent_names
        return names

    def _actor_can_assign_role(self, actor: User, role: Role) -> bool:
        """A team manager can assign a role only when they already hold every permission on it.

        Roles that include anything the manager was not given, including Roles &
        Permissions, stay out of the invite list. At least one delegable
        permission is required so an empty or admin-only role cannot be invited.
        """
        if role.is_deleted or role.name.strip().upper() in ("ADMIN", "SUPER_ADMIN"):
            return False
        names = self._role_permission_names(role)
        if not names or not names.issubset(assigned_permissions(self.db, actor)):
            return False
        return any(not self._delegation_forbidden_name(name) for name in names)

    def _assert_actor_can_assign_role(self, actor: User, role: Role) -> None:
        if not self._actor_can_assign_role(actor, role):
            raise AppException(
                message="You can only assign a role whose permissions are already assigned to you",
                status_code=403,
            )

    @staticmethod
    def _delegation_forbidden_name(name: str) -> bool:
        name = name.upper()
        # Prevent chains of delegated user/role/permission management.
        return name.startswith(("USERS_", "ROLES_", "PERMISSIONS_", "ADMIN_PROFILES_"))

    def _eligible_delegated_permissions(
        self, creator: User, role: Role
    ) -> dict[UUID, Permission]:
        allowed_names = assigned_permissions(self.db, creator)
        result = {}
        rows = (
            self.db.execute(
                select(Permission)
                .join(RolePermission, RolePermission.permission_id == Permission.id)
                .where(
                    RolePermission.role_id == role.id, Permission.is_deleted.is_(False)
                )
            )
            .scalars()
            .all()
        )
        parent_ids = None
        if role.parent_id:
            parent_ids = set(
                self.db.scalars(
                    select(RolePermission.permission_id).where(
                        RolePermission.role_id == role.parent_id
                    )
                ).all()
            )
        for permission in rows:
            if role.name.strip().upper() == "AUDITOR" and not is_read_only_permission(
                permission.name
            ):
                continue
            if (
                role.name.strip().upper() == "AI_MODEL_OPERATOR"
                and permission.name.upper()
                in (
                    "INSPECTIONS_ADMIN_REVIEW",
                    "WORKBENCH_REVIEW",
                    "WORKBENCH_INSPECTIONS_REVIEW_CREATE",
                )
            ):
                continue
            if (
                permission.name.upper() in allowed_names
                and (parent_ids is None or permission.id in parent_ids)
                and not self._delegation_forbidden_name(permission.name)
            ):
                result[permission.id] = permission
        return result

    def _set_delegated_permissions(
        self, target: User, creator: User, role: Role, requested: list[UUID] | None
    ) -> None:
        eligible = self._eligible_delegated_permissions(creator, role)
        # None during initial invite means all currently eligible; explicit [] grants nothing.
        selected = set(eligible) if requested is None else set(requested)
        if requested is not None and len(requested) != len(selected):
            raise AppException(message="Duplicate user permission", status_code=422)
        if not selected.issubset(eligible.keys()):
            raise AppException(
                message="Permissions must be a subset of your current permissions and the assigned role",
                status_code=403,
            )
        self.db.query(UserPermissionGrant).filter(
            UserPermissionGrant.user_id == target.id
        ).delete(synchronize_session=False)
        for permission_id in sorted(selected, key=str):
            self.db.add(
                UserPermissionGrant(
                    id=generate_uuid(), user_id=target.id, permission_id=permission_id
                )
            )
        target.delegated_permissions_enabled = True
        self.db.flush()

    def _assert_delegated_scopes(self, creator: User, grants) -> None:
        """No grants = inherit creator access; explicit grants must be narrower."""
        for grant in grants:
            if grant.client_id not in allowed_client_ids(self.db, creator):
                raise AppException(
                    message="Cannot assign an unowned client", status_code=403
                )
            if grant.site_id is None:
                if not has_full_client_scope(self.db, creator, grant.client_id):
                    raise AppException(
                        message="All sites exceeds your assigned scope", status_code=403
                    )
            elif grant.site_id not in allowed_site_ids(
                self.db, creator, grant.client_id
            ):
                raise AppException(
                    message="Cannot assign an unowned site", status_code=403
                )

    def get_delegation_options(self, actor: User) -> dict:
        if not self._can_delegate(actor):
            raise AppException(
                message="Delegated invitations not available", status_code=403
            )
        roles = self.db.scalars(
            select(Role).where(Role.is_deleted.is_(False)).order_by(Role.name)
        ).all()
        options = []
        permission_map = {}
        for role in roles:
            if not self._actor_can_assign_role(actor, role):
                continue
            eligible = self._eligible_delegated_permissions(actor, role)
            if not eligible:
                continue
            options.append(
                {
                    "id": str(role.id),
                    "name": role.name,
                    "parent_id": str(role.parent_id) if role.parent_id else None,
                    "allowed_permission_ids": [
                        str(uid) for uid in sorted(eligible, key=str)
                    ],
                }
            )
            permission_map.update(eligible)
        full_client_ids = [
            str(client_id)
            for client_id in allowed_client_ids(self.db, actor)
            if has_full_client_scope(self.db, actor, client_id)
        ]
        return {
            "roles": options,
            "full_client_ids": full_client_ids,
            "permissions": [
                {"id": str(p.id), "name": p.name, "description": p.description}
                for p in sorted(permission_map.values(), key=lambda x: x.name)
            ],
        }

    def is_user_locked(self, user: User) -> bool:
        """Lock state is derived from locked_until, never stored."""
        return user.locked_until is not None and utc_now() < user.locked_until

    def create_user(
        self,
        user_data: UserCreate,
        current_user: User,
    ) -> User:
        client = None
        site = None

        logger.info(
            "Creating user | first_name=%s | last_name=%s | email=%s | "
            "phone=%s | role_id=%s | client_id=%s | site_id=%s",
            user_data.first_name,
            user_data.last_name,
            user_data.email,
            user_data.phone,
            user_data.role_id,
            user_data.client_id,
            user_data.site_id,
        )

        # ---------------------------------------------------------
        # ROLE VALIDATION
        # ---------------------------------------------------------
        requested_role = self.role_repository.get_by_id(user_data.role_id)
        delegated_invite = not is_root_admin(self.db, current_user)
        if delegated_invite and not self._can_delegate(current_user):
            raise AppException(
                message="This role cannot invite team members", status_code=403
            )

        if requested_role is None or requested_role.is_deleted:
            raise RoleNotFoundException()

        is_admin_role = requested_role.name.strip().upper() == "ADMIN"

        if is_admin_role and not is_root_admin(self.db, current_user):
            raise AppException(
                message="Only a root ADMIN can create users with the ADMIN role.",
                status_code=403,
            )

        role = self._get_assignable_role(
            user_data.role_id,
            allow_admin=is_admin_role,
        )
        if delegated_invite:
            self._assert_delegable_role(role)
            self._assert_actor_can_assign_role(current_user, role)

        # Explicit scopes take precedence. Legacy customer site assignment remains supported.
        from app.modules.users.schemas import AccessScopeInput

        grants = user_data.access_scopes
        if grants is None and user_data.client_id and user_data.site_id:
            grants = [
                AccessScopeInput(
                    client_id=user_data.client_id, site_id=user_data.site_id
                )
            ]
        grants = grants or []
        scope_mode = "RESTRICTED" if grants else "ALL"
        if delegated_invite:
            self._assert_delegated_scopes(current_user, grants)
        elif user_data.permission_ids is not None:
            raise AppException(
                message="Individual permission lists are only set on delegated users",
                status_code=422,
            )
        if (
            user_data.data_scope_mode is not None
            and user_data.data_scope_mode != scope_mode
        ):
            raise AppException(
                message="Data scope mode does not match client/site grants",
                status_code=422,
            )
        # Any role can be invited without scopes. When provided, the same
        # validation and assignment logic applies to every role.
        if user_data.access_scopes is None:
            if user_data.site_id is not None and user_data.client_id is None:
                raise AppException(
                    message="site_id requires client_id", status_code=422
                )
            if user_data.client_id is not None and user_data.site_id is None:
                raise AppException(
                    message="Choose All sites explicitly through access_scopes",
                    status_code=422,
                )

        # ---------------------------------------------------------
        # ACTIVE EMAIL DUPLICATE CHECK
        # ---------------------------------------------------------

        existing_email = self.user_repository.get_by_email(user_data.email)

        if existing_email is not None:
            logger.info(
                "Duplicate email | email=%s",
                user_data.email,
            )

            raise DuplicateUserException("Email already exists.")

        # ---------------------------------------------------------
        # CREATE NEW USER
        # ---------------------------------------------------------

        # Generate an undisclosed placeholder password.
        # The user cannot log in until invitation acceptance.

        placeholder_password = secrets.token_urlsafe(48)

        password_hash = hash_password(placeholder_password)

        # Generate invitation token.
        raw_token = generate_invitation_token()

        token_hash = hash_invitation_token(raw_token)

        invitation_expiry = utc_now() + timedelta(hours=72)

        now = utc_now()

        postal_code = None
        if "postal_code" in user_data.model_fields_set:
            postal_code = validate_postal_code(user_data.country, user_data.postal_code)

        user = User(
            id=generate_uuid(),
            first_name=user_data.first_name,
            last_name=user_data.last_name,
            email=user_data.email,
            password_hash=password_hash,
            country_code=user_data.country_code,
            phone=user_data.phone,
            country=user_data.country,
            state=user_data.state,
            city=user_data.city,
            postal_code=postal_code,
            timezone=user_data.timezone,
            role_id=role.id,
            created_by=current_user.id,
            delegated_permissions_enabled=delegated_invite,
            data_scope_mode=scope_mode,
            client_id=client.id if client else None,
            site_id=site.id if site else None,
            site_name=site.name if site else None,
            created_at=now,
            updated_at=now,
            is_active=False,
            is_deleted=False,
            deleted_at=None,
        )

        # ---------------------------------------------------------
        # SAVE USER
        # ---------------------------------------------------------

        try:
            try:
                self.user_repository.create(user)
                invitation = UserInvitation(
                    id=generate_uuid(),
                    user_id=user.id,
                    token_hash=token_hash,
                    expires_at=invitation_expiry,
                    accepted_at=None,
                    revoked_at=None,
                    created_at=now,
                )

                self.db.add(invitation)
                self.db.flush()
                self._set_scope_grants(
                    user,
                    grants,
                    role,
                    scope_mode=scope_mode,
                )
                if delegated_invite:
                    self._set_delegated_permissions(
                        user, current_user, role, user_data.permission_ids
                    )

            except IntegrityError as exc:
                self.db.rollback()

                error_message = str(exc.orig)

                if "uq_users_email" in error_message:
                    raise DuplicateUserException("Email already exists.")

                if "uq_users_phone" in error_message:
                    raise DuplicateUserException("Phone number already exists.")

                raise

        except Exception:
            self.user_repository.rollback()

            logger.exception(
                "Failed to create user | first_name=%s | last_name=%s | email=%s",
                user_data.first_name,
                user_data.last_name,
                user_data.email,
            )

            raise

        # ---------------------------------------------------------
        # AUDIT LOG
        # ---------------------------------------------------------

        latest_value = model_to_audit_dict(user)
        if delegated_invite:
            latest_value["permission_ids"] = sorted(
                str(grant.permission_id)
                for grant in self.db.scalars(
                    select(UserPermissionGrant).where(
                        UserPermissionGrant.user_id == user.id
                    )
                ).all()
            )
            latest_value["access_scopes"] = sorted(
                f"{grant.client_id}:{grant.site_id or 'ALL_SITES'}"
                for grant in self.db.scalars(
                    select(UserAccessScope).where(UserAccessScope.user_id == user.id)
                ).all()
            )

        self.audit_service.save_log(
            message="User created successfully",
            user_name=user.email,
            operation=OperationType.CREATE,
            module="USER_MANAGEMENT",
            entity_type="USER",
            entity_id=user.id,
            previous_value=None,
            latest_value=json.dumps(
                latest_value,
                default=str,
            ),
            changes=None,
        )

        # ---------------------------------------------------------
        # QUEUE EMAIL
        # ---------------------------------------------------------

        invitation_link = (
            f"{settings.FRONTEND_BASE_URL.rstrip('/')}"
            f"/set-password?type=invitation&token={quote(raw_token)}"
        )

        subject, body = user_invitation_template(
            first_name=user.first_name,
            last_name=user.last_name,
            invitation_link=invitation_link,
        )

        EmailService.queue_email(
            db=self.db,
            event_type="USER_INVITATION",
            entity_type="USER",
            entity_id=invitation.id,
            recipient_email=user.email,
            subject=subject,
            body=body,
        )

        # ---------------------------------------------------------
        # COMMIT EVERYTHING
        # ---------------------------------------------------------

        self.user_repository.commit()

        # Invitation delivery is handled by the email worker.

        user = self._attach_reference_names([user])[0]

        return user

    def get_users(
        self,
        current_user: User,
        role_parent_id: UUID | None = None,
        search: str | None = None,
        role_id: UUID | None = None,
        client_id: UUID | None = None,
        site_id: UUID | None = None,
        view: str = "users",
        page: int = 1,
        page_size: int = 10,
    ) -> dict:

        if current_user is None:
            raise AppException(
                message="Current user is required.",
                status_code=401,
            )

        if is_root_admin(self.db, current_user) or self._can_view_own_team(
            current_user
        ):
            users, total = self.user_repository.get_users(
                created_by=None
                if is_root_admin(self.db, current_user)
                else current_user.id,
                role_parent_id=role_parent_id,
                search=search,
                role_id=role_id,
                client_id=client_id,
                site_id=site_id,
                view=view,
                page=page,
                page_size=page_size,
            )
        else:
            # The Users directory is a management view, not a profile view.
            # Never fall back to showing the current user's own record.
            raise AppException(
                message="User management requires an authorized ADMIN child role with USERS_VIEW and USERS_CREATE.",
                status_code=403,
            )

        users = self._attach_reference_names(users)

        total_pages = (total + page_size - 1) // page_size

        return {
            "items": users,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    def get_verified_site_engineers(self) -> list[dict]:
        engineers = (
            self.db.query(User)
            .join(Role, User.role_id == Role.id)
            .join(
                UserProfessionalProfile,
                UserProfessionalProfile.user_id == User.id,
            )
            .filter(
                User.is_active.is_(True),
                User.is_deleted.is_(False),
                Role.is_deleted.is_(False),
                func.upper(func.trim(Role.name)) == "SITE_ENGINEER",
                UserProfessionalProfile.verification_status == "VERIFIED",
            )
            .distinct()
            .order_by(User.first_name.asc())
            .all()
        )

        return [
            {
                "id": engineer.id,
                "full_name": engineer.name,
                "email": engineer.email,
                "role_name": "SITE_ENGINEER",
                "competency_status": "VERIFIED",
            }
            for engineer in engineers
        ]

    def get_user(
        self,
        id: UUID,
        current_user: User,
    ) -> User:
        logger.info(
            "Fetching user | requested_user_id=%s | current_user_id=%s",
            id,
            current_user.id,
        )
        target = self.user_repository.get_by_id(id)
        if target is None:
            raise UserNotFoundException()
        if is_root_admin(self.db, current_user) or (
            self._can_delegate(current_user)
            and target.created_by == current_user.id
            and target.delegated_permissions_enabled
        ):
            return self._attach_reference_names([target])[0]
        # Non-privileged users can only view themselves.
        if id != current_user.id:
            raise UserNotFoundException()
        user = self.user_repository.get_by_id(current_user.id)
        if user is None:
            raise UserNotFoundException()
        return self._attach_reference_names([user])[0]

    def update_user(
        self,
        id: UUID,
        user_data: UserUpdate,
        current_user: User,
    ) -> User:
        actor_email = current_user.email

        logger.info(
            "Updating user | user_id=%s",
            id,
        )

        user = self.user_repository.get_by_id(id)

        if user is None:
            raise UserNotFoundException()

        self._assert_manage_user(user, current_user)
        target_role = self.role_repository.get_by_id(user.role_id)
        if (
            target_role
            and target_role.name.upper() in ("SUPER_ADMIN", "ADMIN")
            and not is_root_admin(self.db, current_user)
        ):
            raise AppException(
                message="Only a root ADMIN can modify administrator accounts",
                status_code=403,
            )

        # ---------------------------------------------------------
        # CAPTURE PREVIOUS VALUE BEFORE ANY MODIFICATION
        # ---------------------------------------------------------

        previous_value = model_to_audit_dict(user)
        if user.delegated_permissions_enabled:
            previous_value["permission_ids"] = sorted(
                str(row.permission_id)
                for row in self.db.scalars(
                    select(UserPermissionGrant).where(
                        UserPermissionGrant.user_id == user.id
                    )
                ).all()
            )
            previous_value["access_scopes"] = sorted(
                f"{g.client_id}:{g.site_id or 'ALL_SITES'}"
                for g in self.db.scalars(
                    select(UserAccessScope).where(UserAccessScope.user_id == user.id)
                ).all()
            )

        # ---------------------------------------------------------
        # BASIC USER DETAILS
        # ---------------------------------------------------------

        if user_data.first_name is not None:
            user.first_name = user_data.first_name

        if user_data.last_name is not None:
            user.last_name = user_data.last_name

        # ---------------------------------------------------------
        # EMAIL DUPLICATE CHECK
        # ---------------------------------------------------------

        if user_data.email is not None:
            existing_email = self.user_repository.get_by_email(user_data.email)

            if existing_email is not None and existing_email.id != id:
                logger.info(
                    "Duplicate email during update | email=%s",
                    user_data.email,
                )

                raise DuplicateUserException("Email already exists.")

            user.email = user_data.email

        # ---------------------------------------------------------
        # PHONE
        # ---------------------------------------------------------

        if user_data.phone is not None:
            existing_phone = self.user_repository.get_by_phone(user_data.phone)

            if existing_phone is not None and existing_phone.id != id:
                logger.info(
                    "Duplicate phone during update | phone=%s",
                    user_data.phone,
                )

                raise DuplicateUserException("Phone number already exists.")

            user.phone = user_data.phone

        # ---------------------------------------------------------
        # LOCATION / TIMEZONE
        # ---------------------------------------------------------

        if user_data.country_code is not None:
            user.country_code = user_data.country_code

        if "postal_code" in user_data.model_fields_set:
            user.postal_code = validate_postal_code(
                user_data.country if user_data.country is not None else user.country,
                user_data.postal_code,
            )
        elif (
            user_data.country is not None
            and user_data.country != user.country
            and user.postal_code is not None
        ):
            user.postal_code = validate_postal_code(user_data.country, user.postal_code)

        if user_data.country is not None:
            user.country = user_data.country

        if "state" in user_data.model_fields_set:
            user.state = user_data.state

        if user_data.city is not None:
            user.city = user_data.city

        if user_data.timezone is not None:
            user.timezone = user_data.timezone

        previous_role_id = user.role_id
        # ---------------------------------------------------------
        # ROLE UPDATE
        # ---------------------------------------------------------

        if user_data.role_id is not None:
            role = self._get_assignable_role(
                user_data.role_id, allow_admin=is_root_admin(self.db, current_user)
            )
            if user.delegated_permissions_enabled:
                self._assert_delegable_role(role)
            if not is_root_admin(self.db, current_user):
                self._assert_actor_can_assign_role(current_user, role)
            user.role_id = role.id

        # ---------------------------------------------------------
        # DETERMINE EFFECTIVE ROLE
        # ---------------------------------------------------------

        role = self.role_repository.get_by_id(user.role_id)

        if role is None or role.is_deleted:
            raise RoleNotFoundException()

        # ---------------------------------------------------------
        # ASSIGNMENT UPDATE
        # ---------------------------------------------------------

        from app.modules.users.schemas import AccessScopeInput

        grants = user_data.access_scopes
        if grants is None and (
            "client_id" in user_data.model_fields_set
            or "site_id" in user_data.model_fields_set
        ):
            client_id = (
                user_data.client_id
                if "client_id" in user_data.model_fields_set
                else user.client_id
            )
            site_id = (
                user_data.site_id
                if "site_id" in user_data.model_fields_set
                else user.site_id
            )
            if client_id is not None and site_id is None:
                raise AppException(
                    message="Choose All sites explicitly through access_scopes",
                    status_code=422,
                )
            if client_id is None and site_id is not None:
                raise AppException(
                    message="site_id requires client_id", status_code=422
                )
            grants = (
                [AccessScopeInput(client_id=client_id, site_id=site_id)]
                if client_id
                else []
            )
        if grants is None and "role_id" in user_data.model_fields_set:
            # Explicit role changes do not silently carry grants forward.
            grants = [] if role.id != previous_role_id else None
        if grants is not None or user_data.data_scope_mode is not None:
            if grants is None:
                from app.modules.users.schemas import AccessScopeInput

                grants = [
                    AccessScopeInput(client_id=g.client_id, site_id=g.site_id)
                    for g in self.db.query(UserAccessScope)
                    .filter(UserAccessScope.user_id == user.id)
                    .all()
                ]
            expected_mode = "RESTRICTED" if grants else "ALL"
            if (
                user_data.data_scope_mode is not None
                and user_data.data_scope_mode != expected_mode
            ):
                raise AppException(
                    message="Data scope mode does not match selected grants",
                    status_code=422,
                )
            if user.delegated_permissions_enabled:
                creator = (
                    self.user_repository.get_by_id(user.created_by)
                    if user.created_by
                    else None
                )
                if creator is None or not creator.is_active:
                    raise AppException(
                        message="Delegating reviewer is inactive", status_code=403
                    )
                self._assert_delegated_scopes(creator, grants)
            self._set_scope_grants(user, grants, role, scope_mode=expected_mode)

        # Delegated permissions are per-user, never shared role_permissions.
        if user.delegated_permissions_enabled:
            requested_ids = user_data.permission_ids
            if requested_ids is None and role.id != previous_role_id:
                requested_ids = [
                    g.permission_id
                    for g in self.db.scalars(
                        select(UserPermissionGrant).where(
                            UserPermissionGrant.user_id == user.id
                        )
                    ).all()
                ]
                creator = (
                    self.user_repository.get_by_id(user.created_by)
                    if user.created_by
                    else None
                )
                if creator is None:
                    raise AppException(
                        message="Delegating reviewer no longer exists", status_code=403
                    )
                allowed_ids = self._eligible_delegated_permissions(creator, role).keys()
                requested_ids = [pid for pid in requested_ids if pid in allowed_ids]
            if requested_ids is not None:
                creator = (
                    self.user_repository.get_by_id(user.created_by)
                    if user.created_by
                    else None
                )
                if creator is None or not creator.is_active:
                    raise AppException(
                        message="Delegating reviewer is inactive", status_code=403
                    )
                self._set_delegated_permissions(user, creator, role, requested_ids)
        elif user_data.permission_ids is not None:
            raise AppException(
                message="This user uses role-based permissions", status_code=422
            )

        # ---------------------------------------------------------
        # UPDATE TIMESTAMP
        # ---------------------------------------------------------

        user.updated_at = utc_now()

        # ---------------------------------------------------------
        # SAVE USER
        # ---------------------------------------------------------

        try:
            self.user_repository.update(user)

        except Exception:
            self.user_repository.rollback()

            logger.exception(
                "Failed to update user | user_id=%s",
                id,
            )

            raise

        # ---------------------------------------------------------
        # CAPTURE LATEST VALUE
        # ---------------------------------------------------------

        latest_value = model_to_audit_dict(user)
        if user.delegated_permissions_enabled:
            latest_value["permission_ids"] = sorted(
                str(row.permission_id)
                for row in self.db.scalars(
                    select(UserPermissionGrant).where(
                        UserPermissionGrant.user_id == user.id
                    )
                ).all()
            )
            latest_value["access_scopes"] = sorted(
                f"{g.client_id}:{g.site_id or 'ALL_SITES'}"
                for g in self.db.scalars(
                    select(UserAccessScope).where(UserAccessScope.user_id == user.id)
                ).all()
            )

        # ---------------------------------------------------------
        # CALCULATE CHANGES
        # ---------------------------------------------------------

        changes = calculate_changes(
            json.dumps(previous_value, default=str),
            json.dumps(latest_value, default=str),
        )

        # ---------------------------------------------------------
        # CREATE APPLICATION LOG
        # ---------------------------------------------------------

        self.audit_service.save_log(
            message="User updated successfully",
            user_name=actor_email,
            operation=OperationType.UPDATE,
            module="USER_MANAGEMENT",
            entity_type="USER",
            entity_id=user.id,
            previous_value=json.dumps(
                previous_value,
                default=str,
            ),
            latest_value=json.dumps(
                latest_value,
                default=str,
            ),
            changes=json.dumps(
                changes,
                default=str,
            ),
        )

        logger.info(
            "User updated successfully | user_id=%s",
            id,
        )
        self.user_repository.commit()
        user = self._attach_reference_names([user])[0]
        return user

    def delete_user(
        self,
        user_id: UUID,
        current_user: User,
    ):
        user = self.user_repository.get_by_id(user_id)

        if user is None:
            raise UserNotFoundException()
        self._assert_manage_user(user, current_user)
        target_role = self.role_repository.get_by_id(user.role_id)
        if (
            target_role
            and target_role.name.upper() in ("SUPER_ADMIN", "ADMIN")
            and not is_root_admin(self.db, current_user)
        ):
            raise AppException(
                message="Only a root ADMIN can delete administrator accounts",
                status_code=403,
            )

        # ---------------------------------------------------------
        # CAPTURE USER STATE BEFORE DELETE
        # ---------------------------------------------------------

        previous_value = model_to_audit_dict(user)

        try:
            # -----------------------------------------------------
            # 1. Unassign engineer from tickets
            # 2. Reset ticket status to OPEN
            # -----------------------------------------------------

            self.user_repository.unassign_tickets(user.id)

            # -----------------------------------------------------
            # 3. Soft delete user
            # -----------------------------------------------------

            user.email = f"{user.email}_deleted"
            user.phone = f"{user.phone}_deleted"
            user.is_deleted = True

            deleted_at = utc_now()

            user.deleted_at = deleted_at
            user.updated_at = deleted_at

            self.user_repository.update(user)

        except Exception:
            self.user_repository.rollback()

            logger.exception(
                "Failed to delete user | user_id=%s",
                user_id,
            )

            raise

        # ---------------------------------------------------------
        # CAPTURE USER STATE AFTER DELETE
        # ---------------------------------------------------------

        latest_value = model_to_audit_dict(user)

        # ---------------------------------------------------------
        # CALCULATE CHANGES
        # ---------------------------------------------------------

        changes = calculate_changes(
            json.dumps(previous_value),
            json.dumps(latest_value),
        )

        # ---------------------------------------------------------
        # CREATE APPLICATION LOG
        # ---------------------------------------------------------

        self.audit_service.save_log(
            message="User deleted successfully",
            user_name=current_user.email,
            operation=OperationType.DELETE,
            module="USER_MANAGEMENT",
            entity_type="USER",
            entity_id=user.id,
            previous_value=json.dumps(
                previous_value,
                default=str,
            ),
            latest_value=json.dumps(
                latest_value,
                default=str,
            ),
            changes=json.dumps(
                changes,
                default=str,
            ),
        )

        logger.info(
            "User deleted successfully | user_id=%s | performed_by=%s",
            user_id,
            current_user.email,
        )
        self.user_repository.commit()

    def get_entitlements(
        self,
        user: User,
    ) -> UserEntitlementsResponse:
        logger.info(
            "Fetching user entitlements | user_id=%s",
            user.id,
        )
        role = self.role_repository.get_by_id(user.role_id)
        if role is None or role.is_deleted:
            raise RoleNotFoundException()
        from app.modules.users.schemas import AccessScopeInput

        role_name = role.name
        parent = (
            self.role_repository.get_by_id(role.parent_id) if role.parent_id else None
        )
        login_type = parent.name if parent else role.name
        return UserEntitlementsResponse(
            id=user.id,
            name=user.name,
            email=user.email,
            role_id=user.role_id,
            role_name=role_name,
            login_type=login_type,
            client_id=user.client_id,
            site_id=user.site_id,
            permissions=sorted(assigned_permissions(self.db, user)),
            data_scope_mode=user.data_scope_mode,
            created_by=user.created_by,
            delegated_permissions_enabled=user.delegated_permissions_enabled,
            is_root_admin=is_root_admin(self.db, user),
            can_manage_team=can_manage_team(self.db, user),
            access_scopes=[
                AccessScopeInput(client_id=s.client_id, site_id=s.site_id)
                for s in self.db.query(UserAccessScope)
                .filter(UserAccessScope.user_id == user.id)
                .all()
            ],
        )

    def _attach_reference_names(
        self,
        users: list[User],
    ) -> list[User]:

        for user in users:
            from app.modules.users.schemas import AccessScopeInput

            user.full_name = f"{user.first_name} {user.last_name}".strip()
            user.access_scopes = [
                AccessScopeInput(client_id=s.client_id, site_id=s.site_id)
                for s in self.db.query(UserAccessScope)
                .filter(UserAccessScope.user_id == user.id)
                .all()
            ]
            user.is_locked = self.is_user_locked(user)
            role = self.role_repository.get_by_id(user.role_id)
            if role:
                user.role_name = role.name

            permissions = PermissionRepository.get_by_role_id(
                db=self.db,
                role_id=user.role_id,
            )

            user.permissions_count = len(assigned_permissions(self.db, user))
            user.permission_ids = (
                list(
                    self.db.scalars(
                        select(UserPermissionGrant.permission_id).where(
                            UserPermissionGrant.user_id == user.id
                        )
                    ).all()
                )
                if user.delegated_permissions_enabled
                else []
            )
            accepted_invitation = (
                self.db.query(UserInvitation.id)
                .filter(
                    UserInvitation.user_id == user.id,
                    UserInvitation.accepted_at.is_not(None),
                )
                .first()
            )
            any_invitation = (
                self.db.query(UserInvitation.id)
                .filter(UserInvitation.user_id == user.id)
                .first()
            )

            # Legacy accounts created before invitation onboarding have no
            # invitation row and already had credentials. Treat them as setup-complete.
            user.invitation_accepted = (
                accepted_invitation is not None or any_invitation is None
            )

            # ST-056: expose the Site Engineer professional profile
            # approval status in the Users API response.
            professional_status = (
                self.db.query(UserProfessionalProfile.verification_status)
                .filter(UserProfessionalProfile.user_id == user.id)
                .first()
            )

            user.professional_verification_status = (
                professional_status[0] if professional_status is not None else None
            )

        return users

    def search_users(
        self,
        search: str,
        current_user: User | None = None,
        view: str = "users",
        page: int = 1,
        page_size: int = 10,
    ) -> dict:
        return self.get_users(
            current_user=current_user,
            search=search,
            view=view,
            page=page,
            page_size=page_size,
        )

    def count_users(self, current_user: User) -> dict:
        if is_root_admin(self.db, current_user):
            return {
                "total_users": self.user_repository.count_total_users(),
                "active_users": self.user_repository.count_active_users(),
                "deactivated_users": self.user_repository.count_deactivated_users(),
            }
        if self._can_view_own_team(current_user):
            users = self.db.scalars(
                select(User).where(
                    User.created_by == current_user.id, User.is_deleted.is_(False)
                )
            ).all()
            user_ids = [u.id for u in users]
            invitation_rows = (
                self.db.execute(
                    select(UserInvitation.user_id, UserInvitation.accepted_at).where(
                        UserInvitation.user_id.in_(user_ids)
                    )
                ).all()
                if user_ids
                else []
            )
            invited = {row.user_id for row in invitation_rows}
            accepted = {
                row.user_id for row in invitation_rows if row.accepted_at is not None
            }
            shown = sum(
                u.is_active or (u.id in invited and u.id not in accepted) for u in users
            )
            return {
                "total_users": len(users),
                "active_users": shown,
                "deactivated_users": len(users) - shown,
            }
        raise AppException(
            message="User management requires an authorized ADMIN child role with USERS_VIEW and USERS_CREATE.",
            status_code=403,
        )

    def _create_invitation(self, user: User):
        now = utc_now()

        # Revoke all previous unaccepted invitations.
        self.db.query(UserInvitation).filter(
            UserInvitation.user_id == user.id,
            UserInvitation.accepted_at.is_(None),
            UserInvitation.revoked_at.is_(None),
        ).update(
            {"revoked_at": now},
            synchronize_session=False,
        )

        raw_token = generate_invitation_token()

        invitation = UserInvitation(
            id=generate_uuid(),
            user_id=user.id,
            token_hash=hash_invitation_token(raw_token),
            expires_at=now + timedelta(hours=72),
            accepted_at=None,
            revoked_at=None,
            created_at=now,
        )

        self.db.add(invitation)

        invitation_link = (
            f"{settings.FRONTEND_BASE_URL.rstrip('/')}"
            f"/set-password?type=invitation&token={quote(raw_token)}"
        )

        subject, body = user_invitation_template(
            first_name=user.first_name,
            last_name=user.last_name,
            invitation_link=invitation_link,
        )

        return EmailService.queue_email(
            db=self.db,
            event_type="USER_INVITATION",
            entity_type="USER",
            entity_id=invitation.id,
            recipient_email=user.email,
            subject=subject,
            body=body,
        )

    def resend_invitation(
        self,
        user_id: UUID,
    ) -> None:

        user = self.user_repository.get_by_id(user_id)

        if user is None:
            raise UserNotFoundException()

        if user.is_active:
            raise AppException(
                message="User is already active. Invitation cannot be resent.",
                status_code=409,
            )
        accepted = (
            self.db.query(UserInvitation.id)
            .filter(
                UserInvitation.user_id == user.id,
                UserInvitation.accepted_at.is_not(None),
            )
            .first()
        )

        if accepted:
            raise AppException(
                message="This user has already accepted an invitation.",
                status_code=409,
            )

        has_invitation = (
            self.db.query(UserInvitation.id)
            .filter(UserInvitation.user_id == user.id)
            .first()
        )
        if has_invitation is None:
            raise AppException(
                message="This legacy account already has credentials. Use Forgot Password if the user cannot sign in.",
                status_code=409,
            )

        self._create_invitation(user)

        self.user_repository.commit()

        # The worker skips revoked invitations before sending/retrying.

    def update_user_status(
        self,
        user_id: UUID,
        is_active: bool,
        current_user: User,
    ) -> User:

        user = self.user_repository.get_by_id(user_id)

        if user is None:
            raise UserNotFoundException()

        self._assert_manage_user(user, current_user)
        if user.id == current_user.id and not is_active:
            raise AppException(
                message="You cannot deactivate your own account.",
                status_code=400,
            )

        if is_active and not user.is_active:
            # A pending invitation must be accepted first.
            accepted_invitation = (
                self.db.query(UserInvitation.id)
                .filter(
                    UserInvitation.user_id == user.id,
                    UserInvitation.accepted_at.is_not(None),
                )
                .first()
            )

            any_invitation = (
                self.db.query(UserInvitation.id)
                .filter(UserInvitation.user_id == user.id)
                .first()
            )

            # Accounts without invitation history are legacy accounts.
            if accepted_invitation is None and any_invitation is not None:
                raise AppException(
                    message="User must accept the invitation before activation.",
                    status_code=409,
                )

        # ---------------------------------------------------------
        # CAPTURE PREVIOUS VALUE BEFORE STATUS CHANGE
        # ---------------------------------------------------------

        previous_value = model_to_audit_dict(user)

        previous_status = user.is_active

        # Avoid creating audit logs for unchanged status.
        if previous_status == is_active:
            return user

        now = utc_now()

        user.is_active = is_active
        user.updated_at = now

        if not is_active:
            # Revoke every active session.
            self.db.query(UserSession).filter(
                UserSession.user_id == user.id,
                UserSession.status == "ACTIVE",
            ).update(
                {
                    UserSession.status: "REVOKED",
                    UserSession.revoked: True,
                    UserSession.revoked_at: now,
                },
                synchronize_session=False,
            )

            # Revoke all refresh tokens.
            self.db.query(RefreshToken).filter(
                RefreshToken.user_id == user.id,
            ).update(
                {
                    RefreshToken.revoked: True,
                    RefreshToken.is_revoked: True,
                },
                synchronize_session=False,
            )

        # ---------------------------------------------------------
        # CAPTURE LATEST VALUE AFTER STATUS CHANGE
        # ---------------------------------------------------------

        self.db.flush()

        latest_value = model_to_audit_dict(user)

        # ---------------------------------------------------------
        # CALCULATE CHANGES
        # ---------------------------------------------------------

        changes = calculate_changes(
            json.dumps(previous_value, default=str),
            json.dumps(latest_value, default=str),
        )

        # ---------------------------------------------------------
        # CREATE APPLICATION AUDIT LOG
        # ---------------------------------------------------------

        action = "activated" if is_active else "deactivated"

        self.audit_service.save_log(
            message=f"User {action} successfully",
            user_name=current_user.email,
            operation=OperationType.UPDATE,
            module="USER_MANAGEMENT",
            entity_type="USER",
            entity_id=user.id,
            previous_value=json.dumps(
                previous_value,
                default=str,
            ),
            latest_value=json.dumps(
                latest_value,
                default=str,
            ),
            changes=json.dumps(
                changes,
                default=str,
            ),
        )

        # ---------------------------------------------------------
        # COMMIT USER STATUS + AUDIT LOG TOGETHER
        # ---------------------------------------------------------

        self.db.commit()
        self.db.refresh(user)

        logger.info(
            "User %s successfully | user_id=%s | performed_by=%s",
            action,
            user_id,
            current_user.email,
        )

        return user
