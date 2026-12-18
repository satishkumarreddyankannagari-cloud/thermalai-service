from datetime import datetime
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.main import app as _app  # noqa: F401 - register all application models
from app.core.exceptions import (
    AppException,
    ClientNotFoundException,
    DuplicateUserException,
    SiteNotFoundException,
)
from app.models.base import Base
from app.modules.clients.models import Client
from app.modules.permissions.models import Permission
from app.modules.role_permissions.models import RolePermission
from app.modules.roles.models import Role
from app.modules.sites.models import Site
from app.modules.users.access_scopes import UserAccessScope
from app.modules.users.models import User
from app.modules.users.permission_grants import UserPermissionGrant
from app.modules.users.schemas import AccessScopeInput, UserCreate, UserUpdate
from app.modules.users.service import UserService
from app.modules.users import service as user_service_module
from app.modules.auth.models import UserInvitation


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _role(db, name="CUSTOMER", parent_id=None):
    role = Role(
        id=uuid4(),
        parent_id=parent_id,
        name=name,
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
        is_deleted=False,
    )
    db.add(role)
    db.flush()
    return role


def _client(db, name):
    client = Client(
        name=name,
        client_code=name.upper(),
        industry="Electrical",
        service_model="TEST",
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
        is_deleted=False,
    )
    db.add(client)
    db.flush()
    return client


def _site(db, client, name):
    site = Site(
        client_id=client.id,
        name=name,
        code=name.upper(),
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
        is_deleted=False,
    )
    db.add(site)
    db.flush()
    return site


def _user(db, role, **overrides):
    values = {
        "first_name": "Test",
        "last_name": "User",
        "email": f"{uuid4()}@example.test",
        "password_hash": "not-used",
        "country_code": "+1",
        "phone": str(uuid4()),
        "country": "US",
        "city": "Test",
        "role_id": role.id,
        "created_at": datetime(2026, 1, 1),
        "is_active": True,
        "is_deleted": False,
    }
    values.update(overrides)
    user = User(**values)
    db.add(user)
    db.flush()
    return user


@pytest.mark.parametrize(
    ("grants", "scope_mode", "message"),
    [
        (
            lambda client, site: [
                AccessScopeInput(client_id=client, site_id=site),
                AccessScopeInput(client_id=client, site_id=site),
            ],
            None,
            "Duplicate client/site assignment",
        ),
        (
            lambda client, site: [
                AccessScopeInput(client_id=client, site_id=None),
                AccessScopeInput(client_id=client, site_id=site),
            ],
            None,
            "Choose either All sites",
        ),
        (
            lambda client, site: [AccessScopeInput(client_id=client, site_id=site)],
            "invalid",
            "Invalid data scope mode",
        ),
        (
            lambda client, site: [AccessScopeInput(client_id=client, site_id=site)],
            "ALL",
            "ALL scope cannot include",
        ),
    ],
)
def test_scope_grant_validation_rejects_ambiguous_or_inconsistent_assignments(
    db, grants, scope_mode, message
):
    role = _role(db)
    user = _user(db, role)
    client = _client(db, "ACME")
    site = _site(db, client, "North")

    with pytest.raises(AppException, match=message):
        UserService(db)._set_scope_grants(
            user, grants(client.id, site.id), role, scope_mode=scope_mode
        )


def test_scope_grant_validation_rejects_missing_client_and_mismatched_site(db):
    service = UserService(db)
    role = _role(db)
    user = _user(db, role)
    client = _client(db, "ACME")
    other_client = _client(db, "ZEN")
    other_site = _site(db, other_client, "Plant")
    other_site_for_client = _site(db, client, "South")

    with pytest.raises(ClientNotFoundException):
        service._set_scope_grants(
            user,
            [AccessScopeInput(client_id=uuid4(), site_id=None)],
            role,
        )
    with pytest.raises(SiteNotFoundException):
        service._set_scope_grants(
            user,
            [AccessScopeInput(client_id=client.id, site_id=other_site.id)],
            role,
        )
    with pytest.raises(SiteNotFoundException):
        service._validate_customer_assignment(client.id, other_site.id)
    assert service._validate_customer_assignment(client.id, other_site_for_client.id) == (
        client,
        other_site_for_client,
    )


def test_customer_assignment_requires_both_records_and_matching_client(db):
    service = UserService(db)
    client = _client(db, "ACME")
    site = _site(db, client, "North")

    with pytest.raises(ClientNotFoundException):
        service._validate_customer_assignment(None, site.id)
    with pytest.raises(SiteNotFoundException):
        service._validate_customer_assignment(client.id, None)
    with pytest.raises(ClientNotFoundException):
        service._validate_customer_assignment(uuid4(), site.id)
    with pytest.raises(SiteNotFoundException):
        service._validate_customer_assignment(client.id, uuid4())

    assert service._validate_customer_assignment(client.id, site.id) == (client, site)


def test_customer_scope_grants_preserve_legacy_single_site_fields(db):
    role = _role(db, " CUSTOMER ")
    user = _user(db, role)
    client = _client(db, "ACME")
    site = _site(db, client, "North")

    UserService(db)._set_scope_grants(
        user,
        [AccessScopeInput(client_id=client.id, site_id=site.id)],
        role,
    )

    scope = db.scalar(select(UserAccessScope).where(UserAccessScope.user_id == user.id))
    assert (scope.client_id, scope.site_id) == (client.id, site.id)
    assert (user.client_id, user.site_id, user.site_name) == (
        client.id,
        site.id,
        "North",
    )
    assert user.data_scope_mode == "RESTRICTED"


def test_scope_replacement_removes_old_grants_and_handles_multiple_sites(db):
    role = _role(db, "CUSTOMER")
    user = _user(db, role)
    client = _client(db, "ACME")
    north = _site(db, client, "North")
    south = _site(db, client, "South")
    previous_client = _client(db, "OLD")
    user.client_id = previous_client.id
    user.site_id = None
    user.site_name = "Old"
    db.add(UserAccessScope(user_id=user.id, client_id=previous_client.id, site_id=None))
    db.flush()

    UserService(db)._set_scope_grants(
        user,
        [
            AccessScopeInput(client_id=client.id, site_id=north.id),
            AccessScopeInput(client_id=client.id, site_id=south.id),
        ],
        role,
        scope_mode="RESTRICTED",
    )

    grants = db.scalars(
        select(UserAccessScope).where(UserAccessScope.user_id == user.id)
    ).all()
    assert {(grant.client_id, grant.site_id) for grant in grants} == {
        (client.id, north.id),
        (client.id, south.id),
    }
    assert user.client_id == client.id
    assert user.site_id is None
    assert user.site_name is None
    assert user.data_scope_mode == "RESTRICTED"


def test_empty_scope_switches_user_to_all_and_clears_legacy_assignments(db):
    role = _role(db, "SITE_ENGINEER")
    user = _user(db, role, client_id=uuid4(), site_id=uuid4(), site_name="Old")
    UserService(db)._set_scope_grants(user, [], role, scope_mode="ALL")

    assert db.scalars(
        select(UserAccessScope).where(UserAccessScope.user_id == user.id)
    ).all() == []
    assert (user.client_id, user.site_id, user.site_name) == (None, None, None)
    assert user.data_scope_mode == "ALL"


def test_delegated_permissions_are_role_and_creator_limited(db):
    root = _role(db, "ADMIN")
    manager_role = _role(db, "OPERATIONS_MANAGER", parent_id=root.id)
    child_role = _role(db, "AUDITOR", parent_id=root.id)
    permission_rows = {}
    for name in (
        "CLIENTS_VIEW",
        "TICKETS_VIEW_ALL",
        "TICKETS_UPDATE",
        "USERS_CREATE",
        "USERS_VIEW",
    ):
        permission = Permission(
            name=name,
            created_at=datetime(2026, 1, 1),
            is_deleted=False,
        )
        db.add(permission)
        db.flush()
        permission_rows[name] = permission
        db.add(RolePermission(role_id=root.id, permission_id=permission.id))

    # The manager receives only view and create permissions from the root role.
    for name in (
        "CLIENTS_VIEW",
        "TICKETS_VIEW_ALL",
        "USERS_CREATE",
        "USERS_VIEW",
        "TICKETS_UPDATE",
    ):
        db.add(RolePermission(role_id=manager_role.id, permission_id=permission_rows[name].id))
    # A delegated auditor's edit permission is filtered by its read-only policy.
    for name in ("CLIENTS_VIEW", "TICKETS_VIEW_ALL", "TICKETS_UPDATE"):
        db.add(RolePermission(role_id=child_role.id, permission_id=permission_rows[name].id))
    db.flush()
    creator = _user(db, manager_role)
    target = _user(db, child_role, created_by=creator.id)

    service = UserService(db)
    assert service._actor_can_assign_role(creator, child_role)
    eligible = service._eligible_delegated_permissions(creator, child_role)
    assert {permission.name for permission in eligible.values()} == {
        "CLIENTS_VIEW",
        "TICKETS_VIEW_ALL",
    }

    service._set_delegated_permissions(target, creator, child_role, None)
    assert target.delegated_permissions_enabled is True
    assert {
        grant.permission_id
        for grant in db.scalars(
            select(UserPermissionGrant).where(UserPermissionGrant.user_id == target.id)
        ).all()
    } == set(eligible)
    options = service.get_delegation_options(creator)
    auditor = next(option for option in options["roles"] if option["name"] == "AUDITOR")
    assert set(auditor["allowed_permission_ids"]) == {
        str(permission_id) for permission_id in eligible
    }

    with pytest.raises(AppException, match="Duplicate user permission"):
        service._set_delegated_permissions(
            target, creator, child_role, list(eligible) * 2
        )
    with pytest.raises(AppException, match="subset of your current permissions"):
        service._set_delegated_permissions(target, creator, child_role, [uuid4()])

    service._set_delegated_permissions(target, creator, child_role, [])
    assert db.scalars(
        select(UserPermissionGrant).where(UserPermissionGrant.user_id == target.id)
    ).all() == []


def test_delegated_scope_cannot_exceed_creator_site_or_client_access(db):
    root = _role(db, "ADMIN")
    manager_role = _role(db, "OPERATIONS_MANAGER", parent_id=root.id)
    creator = _user(db, manager_role)
    client = _client(db, "ACME")
    allowed_site = _site(db, client, "North")
    other_site = _site(db, client, "South")
    db.add(
        UserAccessScope(
            user_id=creator.id,
            client_id=client.id,
            site_id=allowed_site.id,
        )
    )
    db.flush()
    service = UserService(db)

    service._assert_delegated_scopes(
        creator, [AccessScopeInput(client_id=client.id, site_id=allowed_site.id)]
    )
    with pytest.raises(AppException, match="unowned client"):
        service._assert_delegated_scopes(
            creator, [AccessScopeInput(client_id=uuid4(), site_id=None)]
        )
    with pytest.raises(AppException, match="All sites exceeds"):
        service._assert_delegated_scopes(
            creator, [AccessScopeInput(client_id=client.id, site_id=None)]
        )
    with pytest.raises(AppException, match="unowned site"):
        service._assert_delegated_scopes(
            creator, [AccessScopeInput(client_id=client.id, site_id=other_site.id)]
        )


def test_get_user_hides_other_users_from_non_managers_and_allows_self(db):
    role = _role(db)
    current_user = _user(db, role)
    other_user = _user(db, role)
    service = UserService(db)

    assert service.get_user(current_user.id, current_user).id == current_user.id
    with pytest.raises(AppException) as error:
        service.get_user(other_user.id, current_user)
    assert error.value.status_code == 404
    with pytest.raises(AppException) as missing:
        service.get_user(uuid4(), current_user)
    assert missing.value.status_code == 404


def test_user_directory_requires_a_management_role(db):
    user = _user(db, _role(db))
    service = UserService(db)

    with pytest.raises(AppException) as no_user:
        service.get_users(None)
    assert no_user.value.status_code == 401
    with pytest.raises(AppException) as forbidden:
        service.get_users(user)
    assert forbidden.value.status_code == 403


def test_root_admin_invitation_persists_scoped_user_and_queues_email(db, monkeypatch):
    root = _role(db, "ADMIN")
    target_role = _role(db, "CUSTOMER")
    admin = _user(db, root)
    client = _client(db, "ACME")
    site = _site(db, client, "North")
    queued = []
    monkeypatch.setattr(
        user_service_module.EmailService,
        "queue_email",
        staticmethod(lambda **kwargs: queued.append(kwargs)),
    )
    request = UserCreate(
        first_name="New",
        last_name="Customer",
        email="new.customer@example.com",
        country_code="+1",
        phone="1234567890",
        country="US",
        city="Austin",
        timezone="UTC",
        role_id=target_role.id,
        access_scopes=[AccessScopeInput(client_id=client.id, site_id=site.id)],
        data_scope_mode="RESTRICTED",
    )

    created = UserService(db).create_user(request, admin)

    invitation = db.scalar(
        select(UserInvitation).where(UserInvitation.user_id == created.id)
    )
    assert created.is_active is False
    assert created.created_by == admin.id
    assert (created.client_id, created.site_id, created.site_name) == (
        client.id,
        site.id,
        site.name,
    )
    assert invitation is not None
    assert invitation.token_hash
    assert invitation.expires_at > invitation.created_at
    assert len(queued) == 1
    assert queued[0]["event_type"] == "USER_INVITATION"
    assert queued[0]["recipient_email"] == request.email
    assert "/set-password?" in queued[0]["body"]
    assert "token=" in queued[0]["body"]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"site_id": uuid4()}, "site_id requires client_id"),
        ({"client_id": uuid4()}, "Choose All sites explicitly"),
        ({"permission_ids": []}, "only set on delegated users"),
        ({"data_scope_mode": "RESTRICTED"}, "does not match client/site grants"),
    ],
)
def test_root_admin_invitation_rejects_inconsistent_scope_inputs(db, fields, message):
    admin = _user(db, _role(db, "ADMIN"))
    role = _role(db, "CUSTOMER")
    request = UserCreate(
        first_name="New",
        last_name="Customer",
        email=f"{uuid4()}@example.com",
        country_code="+1",
        phone="1234567890",
        country="US",
        city="Austin",
        timezone="UTC",
        role_id=role.id,
        **fields,
    )

    with pytest.raises(AppException, match=message):
        UserService(db).create_user(request, admin)

    assert db.scalar(select(User).where(User.email == request.email)) is None


def test_root_admin_updates_user_and_preserves_existing_email(db):
    admin = _user(db, _role(db, "ADMIN"))
    target = _user(
        db, _role(db, "CUSTOMER"), email=f"{uuid4()}@example.com"
    )

    updated = UserService(db).update_user(
        target.id,
        UserUpdate(first_name="Updated", email=target.email),
        admin,
    )

    assert updated.first_name == "Updated"
    assert updated.email == target.email
    assert updated.updated_at > target.created_at


def test_update_rejects_email_owned_by_another_user(db):
    admin = _user(db, _role(db, "ADMIN"))
    target = _user(db, _role(db, "CUSTOMER"), email=f"{uuid4()}@example.com")
    other = _user(db, _role(db, "CUSTOMER"), email=f"{uuid4()}@example.com")
    original_email = target.email

    with pytest.raises(DuplicateUserException, match="Email already exists"):
        UserService(db).update_user(
            target.id, UserUpdate(email=other.email), admin
        )

    assert target.email == original_email


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"client_id": uuid4()}, "Choose All sites explicitly"),
        ({"site_id": uuid4()}, "site_id requires client_id"),
    ],
)
def test_update_rejects_ambiguous_legacy_scope_changes(db, fields, message):
    admin = _user(db, _role(db, "ADMIN"))
    target = _user(db, _role(db, "CUSTOMER"))

    with pytest.raises(AppException, match=message):
        UserService(db).update_user(target.id, UserUpdate(**fields), admin)


def test_update_replaces_scope_and_role_change_clears_previous_scope(db):
    admin = _user(db, _role(db, "ADMIN"))
    role = _role(db, "CUSTOMER")
    target = _user(db, role)
    client = _client(db, "ACME")
    site = _site(db, client, "North")
    service = UserService(db)

    updated = service.update_user(
        target.id,
        UserUpdate(
            access_scopes=[AccessScopeInput(client_id=client.id, site_id=site.id)],
            data_scope_mode="RESTRICTED",
        ),
        admin,
    )
    assert updated.data_scope_mode == "RESTRICTED"
    assert (updated.client_id, updated.site_id, updated.site_name) == (
        client.id,
        site.id,
        site.name,
    )

    replacement_role = _role(db, "SITE_ENGINEER")
    updated = service.update_user(
        target.id,
        UserUpdate(role_id=replacement_role.id),
        admin,
    )
    scopes = db.scalars(
        select(UserAccessScope).where(UserAccessScope.user_id == target.id)
    ).all()
    assert updated.role_id == replacement_role.id
    assert scopes == []
    assert updated.data_scope_mode == "ALL"
    assert (updated.client_id, updated.site_id, updated.site_name) == (
        None,
        None,
        None,
    )


def test_delegation_options_and_user_management_reject_unauthorized_actor(db):
    actor = _user(db, _role(db, "CUSTOMER"))
    service = UserService(db)

    with pytest.raises(AppException, match="Delegated invitations not available"):
        service.get_delegation_options(actor)
    with pytest.raises(AppException, match="User is not part of your team"):
        service._assert_manage_user(_user(db, _role(db, "CUSTOMER")), actor)


def test_manager_cannot_manage_user_outside_direct_team(db):
    root = _role(db, "ADMIN")
    manager_role = _role(db, "OPERATIONS_MANAGER", parent_id=root.id)
    for name in ("USERS_VIEW", "USERS_CREATE"):
        permission = Permission(
            name=name,
            created_at=datetime(2026, 1, 1),
            is_deleted=False,
        )
        db.add(permission)
        db.flush()
        db.add(RolePermission(role_id=root.id, permission_id=permission.id))
        db.add(RolePermission(role_id=manager_role.id, permission_id=permission.id))
    db.flush()
    manager = _user(db, manager_role)
    target = _user(db, _role(db, "CUSTOMER"), delegated_permissions_enabled=True)

    with pytest.raises(AppException, match="User is not part of your team"):
        UserService(db)._assert_manage_user(target, manager)


def test_count_users_returns_complete_counts_for_root_admin(db):
    admin = _user(db, _role(db, "ADMIN"))
    _user(db, _role(db, "CUSTOMER"))
    _user(db, _role(db, "CUSTOMER"), is_active=False)

    counts = UserService(db).count_users(admin)

    assert counts == {
        "total_users": 3,
        "active_users": 2,
        "deactivated_users": 1,
    }


def test_count_users_limits_team_counts_and_invitation_state(db):
    root = _role(db, "ADMIN")
    manager_role = _role(db, "OPERATIONS_MANAGER", parent_id=root.id)
    customer_role = _role(db, "CUSTOMER")
    for name in ("USERS_VIEW", "USERS_CREATE"):
        permission = Permission(
            name=name,
            created_at=datetime(2026, 1, 1),
            is_deleted=False,
        )
        db.add(permission)
        db.flush()
        db.add(RolePermission(role_id=root.id, permission_id=permission.id))
        db.add(RolePermission(role_id=manager_role.id, permission_id=permission.id))
    db.flush()
    manager = _user(db, manager_role)
    active = _user(db, customer_role, created_by=manager.id, is_active=True)
    invited = _user(db, customer_role, created_by=manager.id, is_active=False)
    accepted = _user(db, customer_role, created_by=manager.id, is_active=False)
    inactive = _user(db, customer_role, created_by=manager.id, is_active=False)
    now = datetime(2026, 1, 1)
    for user, accepted_at in ((invited, None), (accepted, now)):
        db.add(
            UserInvitation(
                user_id=user.id,
                token_hash=str(uuid4()).replace("-", ""),
                expires_at=now,
                accepted_at=accepted_at,
                revoked_at=None,
                created_at=now,
            )
        )
    db.flush()

    counts = UserService(db).count_users(manager)

    assert counts == {
        "total_users": 4,
        "active_users": 2,
        "deactivated_users": 2,
    }
    assert active.is_active and not inactive.is_active


def test_user_entitlements_include_effective_role_and_access_scopes(db):
    role = _role(db, "SITE_ENGINEER")
    user = _user(db, role, data_scope_mode="RESTRICTED")
    client = _client(db, "ACME")
    site = _site(db, client, "North")
    db.add(UserAccessScope(user_id=user.id, client_id=client.id, site_id=site.id))
    db.flush()

    entitlements = UserService(db).get_entitlements(user)

    assert entitlements.role_name == "SITE_ENGINEER"
    assert entitlements.login_type == "SITE_ENGINEER"
    assert entitlements.data_scope_mode == "RESTRICTED"
    assert entitlements.access_scopes == [
        AccessScopeInput(client_id=client.id, site_id=site.id)
    ]
    assert entitlements.permissions == []


def test_root_admin_soft_deletes_user_and_unassigns_tickets(db):
    admin = _user(db, _role(db, "ADMIN"))
    target = _user(db, _role(db, "SITE_ENGINEER"))
    original_email = target.email
    original_phone = target.phone

    UserService(db).delete_user(target.id, admin)

    assert target.is_deleted is True
    assert target.email == f"{original_email}_deleted"
    assert target.phone == f"{original_phone}_deleted"
    assert target.deleted_at is not None
    assert target.updated_at == target.deleted_at
