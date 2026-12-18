"""Runtime authorization for real roles, permissions and per-user data scopes."""
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.common.utils import normalize_name
from app.core.exceptions import ClientNotFoundException, RoleNotFoundException, SiteNotFoundException, AssetNotFoundException
from app.modules.roles.models import Role
from app.modules.users.models import User
from app.modules.users.access_scopes import UserAccessScope
from app.modules.sites.models import Site
from app.modules.assets.models import Asset
from app.modules.role_permissions.models import RolePermission
from app.modules.permissions.models import Permission

def _role(db: Session, user: User):
    return db.scalar(select(Role).where(Role.id == user.role_id, Role.is_deleted.is_(False))) if user else None

def _get_user_role_name(db: Session, user: User) -> str | None:
    role = _role(db, user)
    return normalize_name(role.name) if role else None

def is_root_admin(db: Session, user: User) -> bool:
    role = _role(db, user)
    return bool(role and not user.delegated_permissions_enabled and role.parent_id is None
                and normalize_name(role.name) == "ADMIN")

def is_admin_child(db: Session, user: User) -> bool:
    role = _role(db, user)
    if not role or role.parent_id is None:
        return False
    parent = db.get(Role, role.parent_id)
    return bool(parent and not parent.is_deleted and normalize_name(parent.name) == "ADMIN")


def is_admin_family(db: Session, user: User) -> bool:
    role = _role(db, user)
    if not role: return False
    if is_root_admin(db, user): return True
    parent = db.get(Role, role.parent_id) if role.parent_id else None
    return bool(parent and not parent.is_deleted and normalize_name(parent.name) == "ADMIN")

def is_read_only_permission(name: str) -> bool:
    """Conservative filter for the existing mixed-prefix permission catalog."""
    name = normalize_name(name)
    return name.startswith("VIEW_") or name.endswith((
        "_VIEW", "_VIEW_ALL", "_LIST_VIEW", "_SEARCH", "_DOWNLOAD",
        "_VIEW_HISTORY", "_EXPORT",
    ))

def assigned_permissions(db: Session, user: User, _seen: set[UUID] | None = None) -> set[str]:
    """Live intersection: role ∩ role parent ∩ user grants ∩ creator authority.

    Never rely on stale tokens for permissions. Cycles, missing creators and
    disabled creators fail closed. Root-created legacy users are unchanged.
    """
    if not user or not user.is_active or user.is_deleted:
        return set()
    seen = set(_seen or ())
    if user.id in seen or len(seen) >= 12:
        return set()
    seen.add(user.id)
    role = _role(db, user)
    if not role:
        return set()
    parent = db.get(Role, role.parent_id) if role.parent_id else None
    if role.parent_id is not None and (not parent or parent.is_deleted):
        return set()
    rows = db.execute(
        select(Permission.id, Permission.name)
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .where(RolePermission.role_id == role.id, Permission.is_deleted.is_(False))
    ).all()
    if parent:
        ceiling = set(db.scalars(select(RolePermission.permission_id)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .where(RolePermission.role_id == parent.id, Permission.is_deleted.is_(False))).all())
        rows = [row for row in rows if row.id in ceiling]
    if user.delegated_permissions_enabled:
        from app.modules.users.permission_grants import UserPermissionGrant
        permitted_ids = set(db.scalars(select(UserPermissionGrant.permission_id)
            .where(UserPermissionGrant.user_id == user.id)).all())
        rows = [row for row in rows if row.id in permitted_ids]
    names = {normalize_name(row.name) for row in rows}
    if normalize_name(role.name) == "AUDITOR":
        names = {name for name in names if is_read_only_permission(name)}
    if user.delegated_permissions_enabled:
        if not user.created_by:
            return set()
        creator = _creator(db, user)
        if not creator:
            return set()
        names &= assigned_permissions(db, creator, seen)
    return names

def can_manage_team(db: Session, user: User) -> bool:
    """A non-delegated ADMIN child can invite/manage only their direct team.

    The check follows live database permissions, not fixed child-role names.
    Requiring view + create makes the same page usable for listing and inviting.
    """
    if (not user or not user.is_active or user.is_deleted
            or user.delegated_permissions_enabled or not is_admin_child(db, user)):
        return False
    return {"USERS_VIEW", "USERS_CREATE"}.issubset(assigned_permissions(db, user))


def has_permission(db: Session, user: User, permission_name: str) -> bool:
    if not user or not user.is_active or user.is_deleted: return False
    return is_root_admin(db, user) or normalize_name(permission_name) in assigned_permissions(db, user)

def _grants(db: Session, user: User):
    return db.scalars(select(UserAccessScope).where(UserAccessScope.user_id == user.id)).all()


def _creator(db: Session, user: User):
    """Return creator of delegated user; deny inaccessible or cyclic chains."""
    if not user or not user.delegated_permissions_enabled:
        return None
    if not user.created_by or user.created_by == user.id:
        return None
    parent = db.get(User, user.created_by)
    if not parent or not parent.is_active or parent.is_deleted:
        return None
    if parent.delegated_permissions_enabled or not is_admin_child(db, parent):
        return None
    return parent


def _locally_unrestricted(db: Session, user: User) -> bool:
    if _grants(db, user) or user.client_id is not None or user.site_id is not None:
        return False
    return is_root_admin(db, user) or user.data_scope_mode == "ALL"


def is_data_unrestricted(db: Session, user: User) -> bool:
    """ALL for a delegated account means ALL inside the creator's access."""
    if not user or not user.is_active or user.is_deleted or _role(db, user) is None:
        return False
    if not _locally_unrestricted(db, user):
        return False
    if user.delegated_permissions_enabled:
        creator = _creator(db, user)
        return bool(creator and not creator.delegated_permissions_enabled and is_data_unrestricted(db, creator))
    return True

def can_view_all(db: Session, user: User, module: str) -> bool:
    # View-all never overrides an explicit client/site restriction.
    return is_data_unrestricted(db, user) and (
        is_root_admin(db, user)
        or has_permission(db, user, f"{module}_VIEW_ALL")
        or has_permission(db, user, f"{module}_VIEW")
    )


def _local_client_ids(db: Session, user: User) -> set[UUID]:
    from app.modules.clients.models import Client
    if _locally_unrestricted(db, user):
        return set(db.scalars(select(Client.id).where(Client.is_deleted.is_(False))).all())
    grants = _grants(db, user)
    if grants:
        requested = {grant.client_id for grant in grants}
        return set(db.scalars(select(Client.id).where(
            Client.id.in_(requested), Client.is_deleted.is_(False))).all())
    if is_admin_child(db, user):
        return set()
    ids = {user.client_id} if user.client_id is not None else set()
    if _get_user_role_name(db, user) in ("SITE_ENGINEER", "FIELD_ENGINEER", "PARTNER"):
        from app.modules.tickets.models import Ticket
        ids.update(db.scalars(select(Ticket.client_id).where(
            Ticket.assigned_site_engineer_id == user.id, Ticket.is_deleted.is_(False))).all())
    return ids


def allowed_client_ids(db: Session, user: User) -> set[UUID]:
    if not user or not user.is_active or user.is_deleted:
        return set()
    local = _local_client_ids(db, user)
    if user.delegated_permissions_enabled:
        creator = _creator(db, user)
        if not creator or creator.delegated_permissions_enabled:
            return set()
        candidates = local & allowed_client_ids(db, creator)
        return {client_id for client_id in candidates if
                allowed_site_ids(db, user, client_id)
                or has_full_client_scope(db, user, client_id)}
    return local


def _local_site_ids(db: Session, user: User, client_id: UUID) -> set[UUID]:
    if _locally_unrestricted(db, user):
        return set(db.scalars(select(Site.id).where(
            Site.client_id == client_id, Site.is_deleted.is_(False))).all())
    grants = _grants(db, user)
    if grants:
        per_client = [g for g in grants if g.client_id == client_id]
        if not per_client:
            return set()
        query = select(Site.id).where(Site.client_id == client_id, Site.is_deleted.is_(False))
        if not any(g.site_id is None for g in per_client):
            query = query.where(Site.id.in_([g.site_id for g in per_client]))
        return set(db.scalars(query).all())
    if is_admin_child(db, user):
        return set()
    ids = {user.site_id} if user.client_id == client_id and user.site_id is not None else set()
    if _get_user_role_name(db, user) in ("SITE_ENGINEER", "FIELD_ENGINEER", "PARTNER"):
        from app.modules.tickets.models import Ticket
        ids.update(db.scalars(select(Ticket.site_id).where(
            Ticket.assigned_site_engineer_id == user.id,
            Ticket.client_id == client_id, Ticket.is_deleted.is_(False))).all())
    return ids


def allowed_site_ids(db: Session, user: User, client_id: UUID) -> set[UUID]:
    if not user or not user.is_active or user.is_deleted:
        return set()
    local = _local_site_ids(db, user, client_id)
    if user.delegated_permissions_enabled:
        creator = _creator(db, user)
        return local & allowed_site_ids(db, creator, client_id) if creator and not creator.delegated_permissions_enabled else set()
    return local


def has_full_client_scope(db: Session, user: User, client_id: UUID) -> bool:
    if not user or not user.is_active or user.is_deleted:
        return False
    local_full = _locally_unrestricted(db, user) or any(
        grant.client_id == client_id and grant.site_id is None for grant in _grants(db, user))
    if user.delegated_permissions_enabled:
        creator = _creator(db, user)
        return bool(local_full and creator and not creator.delegated_permissions_enabled
                    and has_full_client_scope(db, creator, client_id))
    return local_full


def assert_client_writable(db: Session, user: User, client_id: UUID) -> None:
    if not has_full_client_scope(db, user, client_id):
        raise ClientNotFoundException()

def assert_client_visible(db: Session, user: User, client_id: UUID) -> None:
    if client_id not in allowed_client_ids(db, user): raise ClientNotFoundException()

def assert_site_visible(db: Session, user: User, client_id: UUID, site_id: UUID) -> None:
    site = db.scalar(select(Site).where(Site.id == site_id, Site.client_id == client_id, Site.is_deleted.is_(False)))
    if not site or site_id not in allowed_site_ids(db, user, client_id): raise SiteNotFoundException("Site not found")

def assert_asset_visible(db: Session, user: User, client_id: UUID, site_id: UUID, asset_id: UUID) -> None:
    assert_site_visible(db, user, client_id, site_id)
    asset = db.scalar(select(Asset).where(Asset.id == asset_id, Asset.site_id == site_id, Asset.is_deleted.is_(False)))
    if asset is None: raise AssetNotFoundException()

def assert_role_visible(db: Session, user: User, role_id: UUID) -> None:
    if can_view_all(db, user, "roles") or user.role_id == role_id: return
    raise RoleNotFoundException("Role not found")

def is_site_engineer(db: Session, user: User) -> bool:
    return _get_user_role_name(db, user) in ("SITE_ENGINEER", "FIELD_ENGINEER")

# Compatibility for existing repositories that import this helper.
_is_admin_account = is_root_admin
