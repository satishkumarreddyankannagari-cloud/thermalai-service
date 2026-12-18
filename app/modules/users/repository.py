from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.modules.users.models import User
from uuid import UUID
from sqlalchemy import or_, select, update,func
from app.modules.tickets.models import Ticket
from app.modules.auth.models import UserInvitation
from app.modules.users.access_scopes import UserAccessScope
from app.modules.sites.models import Site
from sqlalchemy import and_
from app.modules.roles.models import Role
class UserRepository:
    def __init__(self, db: Session):
        self.db = db
    def create(self, user: User) -> User:
        self.db.add(user)
        self.db.flush()
        self.db.refresh(user)
        return user
    
    def get_by_id(self, id: UUID) -> User | None:
        statement = select(User).where(
            User.id == id,
            User.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_by_email(self, email: str) -> User | None:
        statement = select(User).where(
            User.email == email,
            User.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_all(self) -> list[User]:
        statement = (
            select(User)
            .where(User.is_deleted.is_(False))
            .order_by(User.id)
        )
        return list(self.db.scalars(statement).all())

    # def search_users(self, search: str) -> list[User]:
    #     search_pattern = f"%{search}%"
    #     statement = (
    #         select(User)
    #         .where(
    #             User.is_deleted.is_(False),
    #             or_(
    #                 User.first_name.ilike(search_pattern),
    #                 User.last_name.ilike(search_pattern),
    #                 User.email.ilike(search_pattern),
    #                 User.phone.ilike(search_pattern),
    #                 User.city.ilike(search_pattern),
    #                 User.site_name.ilike(search_pattern),
    #             ),
    #         )
    #         .order_by(User.id)
    #     )
    #     return list(self.db.scalars(statement).all())

    def search_users(
        self,
        search: str,
        view: str = "users",
    ) -> list[User]:
        return self.get_users(
            search=search,
            view=view,
        )

    def get_soft_deleted_match(
        self,
        email: str,
        phone: str,
    ) -> User | None:

        deleted_email = f"{email}_deleted"
        deleted_phone = f"{phone}_deleted"

        statement = select(User).where(
            User.email == deleted_email,
            User.phone == deleted_phone,
            User.is_deleted.is_(True),
        )

        return self.db.scalar(statement)

    def update(self, user: User) -> User:
        self.db.flush()
        self.db.refresh(user)
        return user

    def soft_delete(
        self,
        user: User,
    ) -> User:
        user.is_deleted = True
        user.deleted_at = datetime.now(timezone.utc)
        self.db.flush()
        self.db.refresh(user)
        return user

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()

    def get_by_phone(self, phone: str) -> User | None:
        statement = select(User).where(
            User.phone == phone,
            User.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def unassign_tickets(self, user_id: UUID) -> None:
        statement = (
            update(Ticket)
            .where(
                Ticket.assigned_site_engineer_id == user_id,
                Ticket.is_deleted.is_(False),
            )
            .values(
                assigned_site_engineer_id=None,
                status="OPEN",
            )
        )

        self.db.execute(statement)


    def count_total_users(self) -> int:
        return (
            self.count_active_users()
            + self.count_deactivated_users()
        )


    def count_active_users(self) -> int:
        return self.db.scalar(
            select(func.count(User.id)).where(
                User.is_deleted.is_(False),
                User.is_active.is_(True),
            )
        ) or 0


    def count_deactivated_users(self) -> int:
        accepted_invitation = (
            select(UserInvitation.id)
            .where(
                UserInvitation.user_id == User.id,
                UserInvitation.accepted_at.is_not(None),
            )
            .exists()
        )

        any_invitation = (
            select(UserInvitation.id)
            .where(UserInvitation.user_id == User.id)
            .exists()
        )

        invitation_accepted = accepted_invitation | ~any_invitation

        return self.db.scalar(
            select(func.count(User.id)).where(
                User.is_deleted.is_(False),
                User.is_active.is_(False),
                invitation_accepted,
            )
        ) or 0

    # ---------------------------------------------------------
    # NEW: FILTERED USER LIST
    # ---------------------------------------------------------
        
    def get_users(
        self,
        search: str | None = None,
        role_parent_id: UUID | None = None,
        created_by: UUID | None = None,
        role_id: UUID | None = None,
        client_id: UUID | None = None,
        site_id: UUID | None = None,
        view: str = "users",
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[User], int]:

        conditions = [User.is_deleted.is_(False)]
        if created_by is not None:
            conditions.append(User.created_by == created_by)

        accepted_invitation = (
            select(UserInvitation.id)
            .where(
                UserInvitation.user_id == User.id,
                UserInvitation.accepted_at.is_not(None),
            )
            .exists()
        )

        any_invitation = (
            select(UserInvitation.id)
            .where(UserInvitation.user_id == User.id)
            .exists()
        )

        # Legacy accounts without invitation history are treated as accepted.
        invitation_accepted = accepted_invitation | ~any_invitation

        if view == "users":
            conditions.append(
                User.is_active.is_(True) | (~invitation_accepted)
            )
        elif view == "deactivated":
            conditions.append(
                User.is_active.is_(False) & invitation_accepted
            )

        if search:
            search_pattern = f"%{search.strip()}%"
            conditions.append(
                or_(
                    User.first_name.ilike(search_pattern),
                    User.last_name.ilike(search_pattern),
                    User.email.ilike(search_pattern),
                    User.phone.ilike(search_pattern),
                    User.city.ilike(search_pattern),
                    User.site_name.ilike(search_pattern),
                )
            )

        if role_id is not None:
            conditions.append(User.role_id == role_id)

        if client_id is not None:
            has_client_scope = (
                select(UserAccessScope.id)
                .where(UserAccessScope.user_id == User.id, UserAccessScope.client_id == client_id)
                .exists()
            )
            conditions.append(or_(User.client_id == client_id, has_client_scope))

        if site_id is not None:
            site_client = select(Site.client_id).where(Site.id == site_id).scalar_subquery()
            has_site_scope = (
                select(UserAccessScope.id)
                .where(
                    UserAccessScope.user_id == User.id,
                    or_(
                        UserAccessScope.site_id == site_id,
                        and_(UserAccessScope.site_id.is_(None), UserAccessScope.client_id == site_client),
                    ),
                )
                .exists()
            )
            conditions.append(or_(User.site_id == site_id, has_site_scope))
        
        if role_parent_id is not None:
            conditions.append(
                User.role_id.in_(
                    select(Role.id).where(
                        Role.parent_id == role_parent_id,
                        Role.is_deleted.is_(False),
                    )
                )
            )


        # Count all matching records before applying pagination.
        total = self.db.scalar(
            select(func.count(User.id)).where(*conditions)
        ) or 0

        offset = (page - 1) * page_size

        statement = (
            select(User)
            .where(*conditions)
            .order_by(User.id)
            .offset(offset)
            .limit(page_size)
        )

        users = list(self.db.scalars(statement).all())

        return users, total
