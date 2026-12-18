from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.utils import to_timezone, utc_now
from app.core.access import (
    assert_client_visible,
    assert_site_visible,
    can_view_all,
    allowed_client_ids, allowed_site_ids, assert_client_writable,
    is_site_engineer,
)
from app.core.exceptions import (
    ClientNotFoundException,
    DuplicateSiteException,
    SiteNotFoundException,
)
from app.modules.clients.repository import ClientRepository
from app.modules.sites.models import Site
from app.modules.sites.repository import SiteRepository

from app.modules.sites.schemas import (
    GlobalAssetResponse,
    GlobalClientSitesResponse,
    GlobalSiteResponse,
    SiteCreate,
    SiteResponse,
    SiteUpdate,
    SiteOptionResponse,
)

from app.modules.users.models import User
import json
import logging
from app.common.postal_codes import validate_postal_code

from uuid import UUID

from sqlalchemy.exc import IntegrityError

from app.common.utils import generate_uuid, to_timezone, utc_now
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import model_to_audit_dict, calculate_changes

logger = logging.getLogger(__name__)


class SiteService:

    def __init__(self, db: Session):
        self.db = db
        self.repository = SiteRepository(db)
        self.client_repository = ClientRepository(db)

    def _validate_client(
        self,
        client_id: UUID,
    ) -> None:

        client = self.client_repository.get_by_id(
            client_id
        )

        if client is None:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

    @staticmethod
    def _to_response(
        site: Site,
    ) -> SiteResponse:

        return SiteResponse(
            id=site.id,
            client_id=site.client_id,
            name=site.name,
            code=site.code,
            address=site.address,
            city=site.city,
            state=site.state,
            country=site.country,
            postal_code=site.postal_code,
            timezone=site.timezone,
            latitude=site.latitude,
            longitude=site.longitude,
            is_deleted=site.is_deleted,
            deleted_at=to_timezone(
                site.deleted_at,
                site.timezone,
            ),
            created_at=to_timezone(
                site.created_at,
                site.timezone,
            ),
            updated_at=to_timezone(
                site.updated_at,
                site.timezone,
            ),
        )

    @staticmethod
    def _to_global_client_response(
        client,
    ) -> GlobalClientSitesResponse:

        active_sites = [
            site
            for site in client.sites
            if not site.is_deleted
        ]

        site_responses = []

        total_assets = 0

        for site in active_sites:

            active_assets = [
                asset
                for asset in site.assets
                if not asset.is_deleted
            ]

            total_assets += len(active_assets)

            assets = [
                GlobalAssetResponse(
                    id=asset.id,
                    name=asset.name,
                    code=asset.code,
                    asset_type=asset.asset_type,
                    criticality=asset.criticality,
                )
                for asset in active_assets
            ]

            site_responses.append(
                GlobalSiteResponse(
                    id=site.id,
                    client_id=site.client_id,
                    name=site.name,
                    code=site.code,
                    address=site.address,
                    city=site.city,
                    state=site.state,
                    country=site.country,
                    asset_count=len(active_assets),
                    assets=assets,
                )
            )

        return GlobalClientSitesResponse(
            client_id=client.id,
            client_name=client.name,
            service_model=client.service_model,
            site_count=len(active_sites),
            asset_count=total_assets,
            sites=site_responses,
        )

    def _get_owned_site(
        self,
        client_id: UUID,
        site_id: UUID,
    ) -> Site:

        site = self.repository.get_by_id(
            site_id
        )

        if site is None:
            raise SiteNotFoundException(
                f"Site '{site_id}' not found"
            )

        if site.client_id != client_id:
            raise SiteNotFoundException(
                f"Site '{site_id}' does not belong "
                f"to client '{client_id}'"
            )

        return site

    def create_site(
        self,
        client_id: UUID,
        data: SiteCreate,
        trace_id: str,
        current_user: User,
    ) -> SiteResponse:

        logger.info(
            "Creating site | client_id=%s | code=%s | trace_id=%s",
            client_id,
            data.code,
            trace_id,
        )

        # Creating a new site requires entire-client scope. A one-site grant is insufficient.
        assert_client_writable(self.db, current_user, client_id)
        # Verify that the current user can access this client.
        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        self._validate_client(client_id)

        existing_site = self.repository.get_by_client_and_code(
            client_id,
            data.code,
        )

        if existing_site:
            logger.info(
                "Duplicate site code | client_id=%s | code=%s | trace_id=%s",
                client_id,
                data.code,
                trace_id,
            )
            raise DuplicateSiteException(
                f"Site code '{data.code}' already exists. "
                "Please use a different site code."
            )

        validated_postal = validate_postal_code(data.country, data.postal_code)

        try:
            now = utc_now()

            site = Site(
                id=generate_uuid(),
                client_id=client_id,
                name=data.name,
                code=data.code,
                address=data.address,
                city=data.city,
                state=data.state,
                country=data.country,
                postal_code=validated_postal,
                timezone=data.timezone,
                latitude=data.latitude,
                longitude=data.longitude,
                is_deleted=False,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )

            # ---------------------------------------------------------
            # STAGE SITE (repository.create does db.add + db.flush only)
            # ---------------------------------------------------------

            site = self.repository.create(site)

            # ---------------------------------------------------------
            # STAGE AUDIT LOG (same session — no commit inside)
            # ---------------------------------------------------------

            ApplicationLogService(self.db).save_log(
                message=f"Site created successfully: {site.name}",
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="SITES",
                entity_type="SITE",
                entity_id=site.id,
                previous_value=None,
                latest_value=json.dumps(
                    model_to_audit_dict(site),
                    default=str,
                ),
                changes=None,
            )

            # ---------------------------------------------------------
            # SINGLE COMMIT — site + audit log persisted atomically
            # ---------------------------------------------------------

            self.db.commit()
            self.db.refresh(site)

            logger.info(
                "Site created successfully | site_id=%s | code=%s | trace_id=%s",
                site.id,
                site.code,
                trace_id,
            )

            return self._to_response(site)

        except IntegrityError as exc:
            self.db.rollback()

            logger.warning(
                "Integrity error creating site | client_id=%s | code=%s | trace_id=%s",
                client_id,
                data.code,
                trace_id,
            )

            raise DuplicateSiteException(
                f"Site code '{data.code}' already exists. "
                "Please use a different site code."
            ) from exc

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to create site | client_id=%s | code=%s | trace_id=%s",
                client_id,
                data.code,
                trace_id,
            )

            raise

    def list_sites(
        self,
        client_id: UUID,
        current_user: User,
    ) -> list[SiteResponse]:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        self._validate_client(client_id)

        granted = allowed_site_ids(self.db, current_user, client_id)
        if not granted: return []
        sites = self.repository.list_by_client(client_id=client_id, site_id=None)
        return [self._to_response(site) for site in sites if site.id in granted]

    def list_all_sites(
        self,
        current_user: User,
    ) -> list[GlobalClientSitesResponse]:

        client_ids = allowed_client_ids(self.db, current_user)
        clients = self.repository.list_global_hierarchy() if can_view_all(self.db, current_user, "sites") else [
            c for cid in client_ids for c in self.repository.get_global_hierarchy_by_client(client_id=cid)]
        responses = []
        seen = set()
        for client in clients:
            if client.id in seen: continue
            seen.add(client.id)
            response = self._to_global_client_response(client)
            if not can_view_all(self.db, current_user, "sites"):
                permitted = allowed_site_ids(self.db, current_user, client.id)
                response.sites = [site for site in response.sites if site.id in permitted]
                response.site_count = len(response.sites)
                response.asset_count = sum(site.asset_count for site in response.sites)
            if response.site_count: responses.append(response)
        return responses

    def list_site_options(
        self,
        current_user: User,
        client_id: UUID | None = None,
    ) -> list[SiteOptionResponse]:

        if client_id is not None:
            assert_client_visible(self.db, current_user, client_id)
            sites = self.repository.list_by_client(client_id=client_id)
        else:
            sites = self.repository.list_all()
        return [SiteOptionResponse(id=site.id, name=site.name) for site in sites
                if site.id in allowed_site_ids(self.db, current_user, site.client_id)]

    def search_all_sites(
        self,
        current_user: User,
        search: str,
    ) -> list[GlobalClientSitesResponse]:

        search = search.strip()

        if not search:
            return []

        needle = search.casefold()
        clients = self.repository.list_global_hierarchy()
        responses = []
        for client in clients:
            if client.id not in allowed_client_ids(self.db, current_user): continue
            response = self._to_global_client_response(client)
            granted = allowed_site_ids(self.db, current_user, client.id)
            response.sites = [site for site in response.sites if site.id in granted and
                              (needle in client.name.casefold() or needle in site.name.casefold() or needle in site.code.casefold())]
            response.site_count = len(response.sites)
            response.asset_count = sum(site.asset_count for site in response.sites)
            if response.site_count: responses.append(response)
        return responses

    def search_sites(
        self,
        client_id: UUID,
        current_user: User,
        search: str,
    ) -> list[SiteResponse]:
        assert_client_visible(self.db, current_user, client_id)
        self._validate_client(client_id)
        sites = self.repository.search_by_client(client_id, search.strip())
        granted = allowed_site_ids(self.db, current_user, client_id)
        return [self._to_response(site) for site in sites if site.id in granted]

    def get_site(
        self,
        client_id: UUID,
        site_id: UUID,
        current_user: User,
    ) -> SiteResponse:

        assert_site_visible(
            self.db,
            current_user,
            client_id,
            site_id,
        )

        site = self._get_owned_site(
            client_id,
            site_id,
        )

        return self._to_response(site)

    def update_site(
        self,
        client_id: UUID,
        site_id: UUID,
        data: SiteUpdate,
        trace_id: str,
        current_user: User,
    ) -> SiteResponse:

        logger.info(
            "Updating site | client_id=%s | site_id=%s | trace_id=%s",
            client_id,
            site_id,
            trace_id,
        )

        assert_site_visible(
            self.db,
            current_user,
            client_id,
            site_id,
        )

        site = self._get_owned_site(
            client_id,
            site_id,
        )

        # ---------------------------------------------------------
        # CAPTURE PREVIOUS VALUE BEFORE ANY MODIFICATION
        # ---------------------------------------------------------

        previous_value = model_to_audit_dict(site)

        update_data = data.model_dump(
            exclude_unset=True,
        )

        # ---------------------------------------------------------
        # DUPLICATE CODE CHECK
        # ---------------------------------------------------------

        if 'country' in update_data or 'postal_code' in update_data:
            update_data['postal_code'] = validate_postal_code(
                update_data.get('country', site.country),
                update_data.get('postal_code', site.postal_code),
            )

        if "code" in update_data:
            existing = (
                self.repository.get_by_client_and_code(
                    client_id,
                    update_data["code"],
                )
            )

            if existing and existing.id != site.id:
                logger.info(
                    "Duplicate site code during update | "
                    "client_id=%s | site_id=%s | code=%s | trace_id=%s",
                    client_id,
                    site_id,
                    update_data["code"],
                    trace_id,
                )
                raise DuplicateSiteException(
                    f"Site code '{update_data['code']}' already exists. "
                    "Please use a different site code."
                )

        # ---------------------------------------------------------
        # APPLY CHANGES + AUDIT IN ONE TRANSACTION
        # ---------------------------------------------------------

        try:
            for field, value in update_data.items():
                setattr(
                    site,
                    field,
                    value,
                )

            site.updated_at = utc_now()

            # ---------------------------------------------------------
            # STAGE SITE UPDATE (repository.update is flush-only)
            # ---------------------------------------------------------

            self.repository.update(site)

            # ---------------------------------------------------------
            # CAPTURE LATEST VALUE + COMPUTE CHANGES
            # ---------------------------------------------------------

            latest_value = model_to_audit_dict(site)

            changes = calculate_changes(
                json.dumps(previous_value, default=str),
                json.dumps(latest_value, default=str),
            )

            # ---------------------------------------------------------
            # STAGE AUDIT LOG (same session — no commit inside)
            # ---------------------------------------------------------

            ApplicationLogService(self.db).save_log(
                message=f"Site updated successfully: {site.name}",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="SITES",
                entity_type="SITE",
                entity_id=site.id,
                previous_value=json.dumps(
                    previous_value,
                    default=str,
                ),
                latest_value=json.dumps(
                    latest_value,
                    default=str,
                ),
                changes=changes,
            )

            # ---------------------------------------------------------
            # SINGLE COMMIT — site + audit log persisted atomically
            # ---------------------------------------------------------

            self.db.commit()
            self.db.refresh(site)

            logger.info(
                "Site updated successfully | site_id=%s | code=%s | trace_id=%s",
                site.id,
                site.code,
                trace_id,
            )

            return self._to_response(site)

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to update site | client_id=%s | site_id=%s | trace_id=%s",
                client_id,
                site_id,
                trace_id,
            )

            raise

    def delete_site(
        self,
        client_id: UUID,
        site_id: UUID,
        trace_id: str,
        current_user: User,
    ) -> None:

        logger.info(
            "Deleting site | client_id=%s | site_id=%s | trace_id=%s",
            client_id,
            site_id,
            trace_id,
        )
        assert_site_visible(
            self.db,
            current_user,
            client_id,
            site_id,
        )

        assert_site_visible(
            self.db,
            current_user,
            client_id,
            site_id,
        )

        site = self._get_owned_site(
            client_id,
            site_id,
        )

        # ---------------------------------------------------------
        # CAPTURE PREVIOUS VALUE BEFORE ANY MODIFICATION
        # ---------------------------------------------------------

        previous_value = model_to_audit_dict(site)

        try:
            # ---------------------------------------------------------
            # STAGE SOFT DELETE (repository.soft_delete is flush-only)
            # ---------------------------------------------------------

            self.repository.soft_delete(site)

            # ---------------------------------------------------------
            # CAPTURE LATEST VALUE + COMPUTE CHANGES
            # ---------------------------------------------------------

            latest_value = model_to_audit_dict(site)

            changes = calculate_changes(
                json.dumps(previous_value, default=str),
                json.dumps(latest_value, default=str),
            )

            # ---------------------------------------------------------
            # STAGE AUDIT LOG (same session — no commit inside)
            # ---------------------------------------------------------

            ApplicationLogService(self.db).save_log(
                message=f"Site deleted successfully: {site.name}",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="SITES",
                entity_type="SITE",
                entity_id=site.id,
                previous_value=json.dumps(
                    previous_value,
                    default=str,
                ),
                latest_value=json.dumps(
                    latest_value,
                    default=str,
                ),
                changes=changes,
            )

            # ---------------------------------------------------------
            # SINGLE COMMIT — soft delete + audit log persisted atomically
            # ---------------------------------------------------------

            self.db.commit()

            logger.info(
                "Site deleted successfully | site_id=%s | code=%s | trace_id=%s",
                site.id,
                site.code,
                trace_id,
            )

        except Exception:
            self.db.rollback()

            logger.exception(
                "Failed to delete site | client_id=%s | site_id=%s | trace_id=%s",
                client_id,
                site_id,
                trace_id,
            )

            raise