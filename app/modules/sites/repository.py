from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.common.utils import utc_now
from app.modules.assets.models import Asset
from app.modules.clients.models import Client
from app.modules.sites.models import Site
from sqlalchemy.orm import Session, selectinload

class SiteRepository:

    def __init__(self, db: Session):
        self.db = db

    def create(self, site: Site) -> Site:
        self.db.add(site)
        self.db.flush()
        return site

    def get_by_id(
        self,
        site_id: UUID,
    ) -> Site | None:
        statement = select(Site).where(
            Site.id == site_id,
            Site.is_deleted.is_(False),
        )

        return self.db.scalar(statement)

    
    def get_by_code(self, site_code: str) -> Site | None:
        statement = select(Site).where(
            Site.code == site_code,
            Site.is_deleted.is_(False),
        )

        sites = list(self.db.scalars(statement).all())

        if len(sites) > 1:
            raise ValueError(
                f"Site code '{site_code}' matches multiple sites."
            )

        return sites[0] if sites else None


    def get_by_client_and_code(
        self,
        client_id: UUID,
        site_code: str,
    ) -> Site | None:
        statement = select(Site).where(
            Site.client_id == client_id,
            Site.code == site_code,
            Site.is_deleted.is_(False),
        )

        return self.db.scalar(statement)

    def list_by_client(
        self,
        client_id: UUID,
        site_id: UUID | None = None,
    ) -> list[Site]:

        statement = select(Site).where(
            Site.client_id == client_id,
            Site.is_deleted.is_(False),
        )

        if site_id is not None:
            statement = statement.where(
                Site.id == site_id,
            )

        statement = statement.order_by(
            Site.id.desc()
        )

        return list(
            self.db.scalars(statement).all()
        )

    def search_by_client(self, client_id: UUID, search: str) -> list[Site]:
        search_pattern = f"%{search}%"
        statement = (
            select(Site)
            .where(
                Site.client_id == client_id,
                Site.is_deleted.is_(False),
                or_(
                    Site.name.ilike(search_pattern),
                    Site.code.ilike(search_pattern),
                    Site.city.ilike(search_pattern),
                    Site.address.ilike(search_pattern),
                    Site.country.ilike(search_pattern),
                ),
            )
            .order_by(Site.id.desc())
        )
        return list(self.db.scalars(statement).all())


    def list_all(self) -> list[Site]:
        statement = (
            select(Site)
            .where(
                Site.is_deleted.is_(False),
            )
            .order_by(Site.id.desc())
        )

        return list(
            self.db.scalars(statement).all()
        )

    def search_all(self, search: str) -> list[Site]:
        search_pattern = f"%{search.strip()}%"

        statement = (
            select(Site)
            .where(
                Site.is_deleted.is_(False),
                or_(
                    Site.name.ilike(search_pattern),
                    Site.code.ilike(search_pattern),
                    Site.city.ilike(search_pattern),
                    Site.address.ilike(search_pattern),
                    Site.country.ilike(search_pattern),
                ),
            )
            .order_by(Site.id.desc())
        )

        return list(
            self.db.scalars(statement).all()
        )
    def search_global_hierarchy(
        self,
        search: str,
    ) -> list[Client]:

        search_pattern = f"%{search.strip()}%"

        matching_client_ids = select(Client.id).where(
            Client.is_deleted.is_(False),
            Client.name.ilike(search_pattern),
        )

        matching_site_ids = select(Site.id).where(
            Site.is_deleted.is_(False),
            or_(
                Site.name.ilike(search_pattern),
                Site.code.ilike(search_pattern),
                Site.city.ilike(search_pattern),
                Site.state.ilike(search_pattern),
                Site.country.ilike(search_pattern),
                Site.address.ilike(search_pattern),
            ),
        )

        matching_asset_site_ids = (
            select(Asset.site_id)
            .where(
                Asset.is_deleted.is_(False),
                or_(
                    Asset.name.ilike(search_pattern),
                    Asset.code.ilike(search_pattern),
                    Asset.asset_type.ilike(search_pattern),
                ),
            )
        )

        statement = (
            select(Client)
            .where(
                Client.is_deleted.is_(False),
                or_(
                    Client.id.in_(matching_client_ids),
                    Client.id.in_(
                        select(Site.client_id).where(
                            Site.id.in_(matching_site_ids)
                        )
                    ),
                    Client.id.in_(
                        select(Site.client_id).where(
                            Site.id.in_(matching_asset_site_ids)
                        )
                    ),
                ),
            )
            .options(
                selectinload(Client.sites)
                .selectinload(Site.assets)
            )
            .order_by(Client.name.asc())
        )

        return list(
            self.db.scalars(statement).unique().all()
        )
    

    def list_global_hierarchy(self) -> list[Client]:
        statement = (
            select(Client)
            .where(
                Client.is_deleted.is_(False),
            )
            .options(
                selectinload(Client.sites)
                .selectinload(Site.assets)
            )
            .order_by(Client.name.asc())
        )

        return list(
            self.db.scalars(statement).unique().all()
        )
    def get_global_hierarchy_by_client(
        self,
        client_id: UUID,
        ) -> list[Client]:

        statement = (
            select(Client)
            .where(
                Client.id == client_id,
                Client.is_deleted.is_(False),
            )
            .options(
                selectinload(Client.sites)
                .selectinload(Site.assets)
            )
        )

        return list(
            self.db.scalars(statement).unique().all()
        )

    def update(self, site: Site) -> Site:
        site.updated_at = utc_now()

        self.db.flush()

        return site

    def soft_delete(self, site: Site) -> Site:
        site.is_deleted = True
        site.deleted_at = utc_now()
        site.updated_at = utc_now()

        self.db.flush()

        return site