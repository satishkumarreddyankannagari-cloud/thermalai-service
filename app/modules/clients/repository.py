from __future__ import annotations

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.common.utils import utc_now
from app.modules.clients.models import Client, Contact
from app.modules.sites.models import Site
from app.modules.assets.models import Asset
from app.modules.contract_sla.models import Contract, SLA


class ClientRepository:

    def __init__(self, db: Session):
        self.db = db

    def create(
        self,
        client: Client,
    ) -> Client:
        self.db.add(client)
        self.db.flush()
        self.db.refresh(client)
        return client

    def get_by_id(
        self,
        client_id: UUID,
    ) -> Client | None:
        statement = select(Client).where(
            Client.id == client_id,
            Client.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_by_id_with_details(
        self,
        client_id: UUID,
    ) -> Client | None:

        statement = (
            select(Client)
            .where(
                Client.id == client_id,
                Client.is_deleted.is_(False),
            )
            .options(
                selectinload(Client.sites)
                .selectinload(Site.assets),

                selectinload(Client.contracts)
                .selectinload(Contract.slas),
            )
        )

        return self.db.scalar(statement)

    def get_by_name(
        self,
        name: str,
    ) -> Client | None:
        statement = select(Client).where(
            Client.name == name,
            Client.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_by_code(
        self,
        client_code: str,
    ) -> Client | None:
        statement = select(Client).where(
            Client.client_code == client_code,
            Client.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_by_code_any(
        self,
        client_code: str,
    ) -> Client | None:
        statement = select(Client).where(
            Client.client_code == client_code,
        )
        return self.db.scalar(statement)

    def list(self) -> list[Client]:
        statement = (
            select(Client)
            .where(Client.is_deleted.is_(False))
            .options(
                selectinload(Client.sites)
                .selectinload(Site.assets),

                selectinload(Client.contracts)
                .selectinload(Contract.slas),
            )
            .order_by(Client.id.desc())
        )

        return list(self.db.scalars(statement).all())
    def list_options(
        self,
        search: str | None = None,
        client_id: UUID | None = None,
    ) -> list[Client]:
        statement = (
            select(Client)
            .where(
                Client.is_deleted.is_(False)
            )
        )

        if client_id is not None:
            statement = statement.where(Client.id == client_id)

        if search and search.strip():
            search_pattern = f"%{search.strip()}%"
            statement = statement.where(
                or_(
                    Client.name.ilike(search_pattern),
                    Client.client_code.ilike(search_pattern),
                )
            )

        statement = statement.order_by(Client.name.asc())

        return list(
            self.db.scalars(statement).all()
        )

    def search(
        self,
        search: str,
    ) -> list[Client]:
        search_pattern = f"%{search}%"

        statement = (
            select(Client)
            .where(
                Client.is_deleted.is_(False),
                or_(
                    Client.client_code.ilike(search_pattern),
                    Client.name.ilike(search_pattern),
                    Client.industry.ilike(search_pattern),
                    Client.service_model.ilike(search_pattern),
                    Client.email.ilike(search_pattern),
                    Client.phone.ilike(search_pattern),
                    Client.city.ilike(search_pattern),
                    Client.country.ilike(search_pattern),
                ),
            )
            .order_by(Client.id.desc())
        )

        return list(self.db.scalars(statement).all())

    def update(
        self,
        client: Client,
    ) -> Client:
        client.updated_at = utc_now()

        self.db.flush()
        self.db.refresh(client)

        return client

    def soft_delete(
        self,
        client: Client,
    ) -> Client:
        client.is_deleted = True
        client.deleted_at = utc_now()
        client.updated_at = utc_now()

        self.db.flush()
        self.db.refresh(client)

        return client

    def create_contact(
        self,
        contact: Contact,
    ) -> Contact:
        self.db.add(contact)
        self.db.flush()
        self.db.refresh(contact)

        return contact

    def get_contact_by_id(
        self,
        client_id: UUID,
        contact_id: UUID,
    ) -> Contact | None:
        statement = select(Contact).where(
            Contact.id == contact_id,
            Contact.client_id == client_id,
            Contact.is_deleted.is_(False),
        )

        return self.db.scalar(statement)

    def list_contacts(
        self,
        client_id: UUID,
    ) -> list[Contact]:
        statement = (
            select(Contact)
            .where(
                Contact.client_id == client_id,
                Contact.is_deleted.is_(False),
            )
            .order_by(
                Contact.is_primary.desc(),
                Contact.name.asc(),
            )
        )

        return list(self.db.scalars(statement).all())

    def update_contact(
        self,
        contact: Contact,
    ) -> Contact:
        contact.updated_at = utc_now()

        self.db.flush()
        self.db.refresh(contact)

        return contact

    def soft_delete_contact(
        self,
        contact: Contact,
    ) -> Contact:
        contact.is_deleted = True
        contact.deleted_at = utc_now()
        contact.updated_at = utc_now()

        self.db.flush()
        self.db.refresh(contact)

        return contact