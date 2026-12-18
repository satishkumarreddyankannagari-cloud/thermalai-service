from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.modules.sites.models import Site
from app.modules.assets.models import Asset
from app.modules.contract_sla.models import Contract

from app.common.utils import (
    append_deleted_suffix,
    generate_uuid,
    remove_deleted_suffix,
    to_timezone,
    utc_now,
)
from app.core.access import (
    assert_client_visible,
    can_view_all,
    allowed_client_ids, allowed_site_ids, has_full_client_scope, assert_client_writable,
)
from app.core.exceptions import (
    AppException,
    ClientNotFoundException,
    DuplicateClientException,
)
from app.modules.clients.models import Client, Contact
from app.modules.clients.repository import ClientRepository
from app.modules.clients.schemas import (
    ClientCreate,
    ClientResponse,
    ClientUpdate,
    ContactCreate,
    ContactResponse,
    ContactUpdate,
    _normalize_contact_phone,
    ClientDetailResponse,
    ClientDetailSiteResponse,
    ClientDetailSLAResponse,
    ClientDetailContractResponse,
    ClientListResponse,
    ClientOptionResponse,
    DashboardSummaryResponse,
)
from app.modules.users.models import User
from app.modules.audit_logs.utils import calculate_changes, model_to_audit_dict
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.enums import OperationType
import json
from app.common.postal_codes import validate_postal_code


class ClientService:

    def __init__(self, db: Session):
        self.db = db
        self.repository = ClientRepository(db)
        self.audit_service = ApplicationLogService(db)

    def create_client(
        self,
        data: ClientCreate,
        trace_id: str,
        current_user: User | None = None,
    ) -> ClientResponse:

        # Check duplicate client name
        existing_client = self.repository.get_by_name(
            data.name
        )

        if existing_client:
            raise DuplicateClientException(
                f"Client '{data.name}' already exists"
            )

        # Check duplicate client code
        existing_client_code = self.repository.get_by_code(
            data.client_code
        )

        if existing_client_code:
            raise DuplicateClientException(
                f"Client code '{data.client_code}' already exists"
            )

        validated_postal = validate_postal_code(data.country, data.pin_zip_code)

        try:
            now = utc_now()

            client = Client(
                id=generate_uuid(),

                # New Customer fields
                client_code=data.client_code,
                name=data.name,
                industry=data.industry,
                status=data.status,
                service_model=data.service_model,
                health=100,

                # Existing Client fields
                email=data.email,
                country_code=data.country_code,
                gstin=data.gstin,
                pan=data.pan,
                phone=data.phone,
                address=data.company_registered_address,
                city=data.city,
                state=data.state,
                country=data.country,
                postal_code=validated_postal,
                timezone=data.timezone,

                # Existing database-managed fields
                created_at=now,
                updated_at=now,
                is_deleted=False,
                deleted_at=None,
            )

            client = self.repository.create(client)

            # ---------------------------------------------
            # Audit log - CREATE
            # ---------------------------------------------
            latest_value = json.dumps(
                model_to_audit_dict(client),
                default=str,
            )

            self.audit_service.save_log(
                message=(
                    f"Client {client.name} "
                    f"created successfully"
                ),
                user_name=(
                    current_user.email
                    if current_user
                    else None
                ),
                operation=OperationType.CREATE,
                module="CLIENT_MANAGEMENT",
                entity_type="CLIENT",
                entity_id=client.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(client)

            return self._to_response(client)

        except IntegrityError as exc:
            self.db.rollback()

            raise DuplicateClientException(
                f"Client '{data.name}' or "
                f"client code '{data.client_code}' already exists"
            ) from exc

        except Exception:
            self.db.rollback()
            raise

    def list_clients(
        self,
        current_user: User,
    ) -> list[ClientListResponse]:

        if can_view_all(
            self.db,
            current_user,
            "clients",
        ):
            clients = self.repository.list()

            return [
                self._to_list_response(client)
                for client in clients
            ]

        permitted_clients = allowed_client_ids(self.db, current_user)
        if not permitted_clients:
            return []
        # Keep the existing repository and response model, but never serialize
        # unassigned sites/assets or client-wide contracts for site-only users.
        clients = [self.repository.get_by_id(cid) for cid in permitted_clients]
        return [
            self._to_list_response(
                client,
                permitted_sites=allowed_site_ids(self.db, current_user, client.id),
                include_contract=has_full_client_scope(self.db, current_user, client.id),
            )
            for client in clients if client is not None
        ]

    def get_dashboard_summary(
        self,
        current_user: User,
    ) -> DashboardSummaryResponse:
        # Determine whether the user can see all clients.
        has_global_access = can_view_all(
            self.db,
            current_user,
            "clients",
        )

        from sqlalchemy import select
        allowed_clients = allowed_client_ids(self.db, current_user)
        site_ids = set()
        for cid in allowed_clients:
            site_ids.update(allowed_site_ids(self.db, current_user, cid))
        if not has_global_access and not allowed_clients:
            return DashboardSummaryResponse(total_clients=0, total_sites=0, total_assets=0, active_contracts=0)
        client_filter = [] if has_global_access else [Client.id.in_(allowed_clients)]
        total_clients = self.db.query(func.count(Client.id)).filter(Client.is_deleted.is_(False), *client_filter).scalar() or 0
        site_filter = [] if has_global_access else [Site.id.in_(site_ids)]
        total_sites = self.db.query(func.count(Site.id)).filter(Site.is_deleted.is_(False), *site_filter).scalar() or 0
        total_assets = self.db.query(func.count(Asset.id)).join(Site, Asset.site_id == Site.id).filter(
            Asset.is_deleted.is_(False), Site.is_deleted.is_(False), *site_filter).scalar() or 0
        full_client_ids = {
            cid for cid in allowed_clients
            if has_full_client_scope(self.db, current_user, cid)
        }
        contract_filter = [] if has_global_access else [Contract.client_id.in_(full_client_ids)]
        active_contracts = self.db.query(func.count(Contract.id)).filter(
            Contract.is_deleted.is_(False), func.lower(Contract.status) == "active", *contract_filter).scalar() or 0

        return DashboardSummaryResponse(
            total_clients=total_clients,
            total_sites=total_sites,
            total_assets=total_assets,
            active_contracts=active_contracts,
        )

    def list_client_options(
        self,
        current_user: User,
        search: str | None = None,
    ) -> list[ClientOptionResponse]:

        if can_view_all(
            self.db,
            current_user,
            "clients",
        ):
            clients = self.repository.list_options(search=search)

            return [
                ClientOptionResponse(
                    id=client.id,
                    name=client.name,
                )
                for client in clients
            ]

        permitted = allowed_client_ids(self.db, current_user)
        return [ClientOptionResponse(id=client.id, name=client.name)
                for client in self.repository.list_options(search=search) if client.id in permitted]

    def search_clients(
        self,
        current_user: User,
        search: str,
    ) -> list[ClientResponse]:

        if can_view_all(
            self.db,
            current_user,
            "clients",
        ):
            clients = self.repository.search(
                search.strip()
            )

            return [
                self._to_response(client)
                for client in clients
            ]

        permitted = allowed_client_ids(self.db, current_user)
        return [self._to_response(client) for client in self.repository.search(search.strip()) if client.id in permitted]

    def get_client(
        self,
        client_id: UUID,
        current_user: User,
    ) -> ClientResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        client = self.repository.get_by_id(
            client_id
        )

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        return self._to_response(client)
    def get_client_detail(
        self,
        client_id: UUID,
        current_user: User,
    ) -> ClientDetailResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        client = self.repository.get_by_id_with_details(
            client_id
        )

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        permitted_sites = allowed_site_ids(self.db, current_user, client_id)
        active_sites = [
            site for site in client.sites
            if not site.is_deleted and site.id in permitted_sites
        ]

        active_contracts = [
            contract for contract in client.contracts
            if not contract.is_deleted and has_full_client_scope(self.db, current_user, client_id)
        ]

        site_responses = []

        asset_count = 0

        for site in active_sites:

            active_assets = [
                asset
                for asset in site.assets
                if not asset.is_deleted
            ]

            asset_count += len(active_assets)

            site_responses.append(
                ClientDetailSiteResponse(
                    id=site.id,
                    name=site.name,
                    code=site.code,
                    city=site.city,
                    state=site.state,
                    country=site.country,
                    asset_count=len(active_assets),
                )
            )

        contract_responses = []

        for contract in active_contracts:

            active_slas = [
                sla
                for sla in contract.slas
                if not sla.is_deleted
            ]

            contract_responses.append(
                ClientDetailContractResponse(
                    id=contract.id,
                    contract_number=contract.contract_number,
                    status=contract.status,
                    start_date=contract.start_date,
                    end_date=contract.end_date,
                    annual_value=contract.annual_value,
                    currency=contract.currency,
                    inspection_frequency=contract.inspection_frequency,
                    slas=[
                        ClientDetailSLAResponse(
                            id=sla.id,
                            time_to_accept=sla.time_to_accept,
                            time_to_visit=sla.time_to_visit,
                            time_to_report=sla.time_to_report,
                        )
                        for sla in active_slas
                    ],
                )
            )

        return ClientDetailResponse(
            id=client.id,
            client_code=client.client_code,
            name=client.name,
            industry=client.industry,
            status=client.status,
            service_model=client.service_model,
            health=client.health,
            email=client.email,
            country_code=client.country_code,
            phone=client.phone,
            company_registered_address=client.address,
            city=client.city,
            state=client.state,
            country=client.country,
            gstin=client.gstin,
            pan=client.pan,
            pin_zip_code=client.postal_code,
            timezone=client.timezone,
            site_count=len(active_sites),
            asset_count=asset_count,
            sites=site_responses,
            contracts=contract_responses,
            is_deleted=client.is_deleted,
            deleted_at=to_timezone(
                client.deleted_at,
                client.timezone,
            ),
            created_at=to_timezone(
                client.created_at,
                client.timezone,
            ),
            updated_at=to_timezone(
                client.updated_at,
                client.timezone,
            ),
        )

    def update_client(
        self,
        client_id: UUID,
        data: ClientUpdate,
        trace_id: str,
        current_user: User,
    ) -> ClientResponse:

        assert_client_writable(self.db, current_user, client_id)
        client = self.repository.get_by_id(
            client_id
        )

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        update_data = data.model_dump(
            exclude_unset=True
        )

        # Check duplicate client code during update
        if "client_code" in update_data:
            existing_client_code = (
                self.repository.get_by_code(
                    update_data["client_code"]
                )
            )

            if (
                existing_client_code
                and existing_client_code.id != client.id
            ):
                raise DuplicateClientException(
                    f"Client code "
                    f"'{update_data['client_code']}' "
                    "already exists"
                )

        if 'country' in update_data or 'pin_zip_code' in update_data:
            update_data['pin_zip_code'] = validate_postal_code(
                update_data.get('country', client.country),
                update_data.get('pin_zip_code', client.postal_code),
            )

        try:
            # ---------------------------------------------
            # Capture previous value BEFORE update
            # ---------------------------------------------
            previous_value = json.dumps(
                model_to_audit_dict(client),
                default=str,
            )

            # ---------------------------------------------
            # Update client
            # ---------------------------------------------
            field_mapping = {
                "company_registered_address": "address",
                "pin_zip_code": "postal_code",
            }

            for field, value in update_data.items():
                model_field = field_mapping.get(field, field)

                setattr(
                    client,
                    model_field,
                    value,
                )

            self.repository.update(client)

            # ---------------------------------------------
            # Capture latest value AFTER update
            # ---------------------------------------------
            latest_value = json.dumps(
                model_to_audit_dict(client),
                default=str,
            )

            # ---------------------------------------------
            # Calculate changes
            # ---------------------------------------------
            changes = calculate_changes(
                previous_value,
                latest_value,
            )

            # ---------------------------------------------
            # Audit log - UPDATE
            # ---------------------------------------------
            self.audit_service.save_log(
                message=(
                    f"Client {client.name} "
                    f"updated successfully"
                ),
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="CLIENT_MANAGEMENT",
                entity_type="CLIENT",
                entity_id=client.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(client)

            return self._to_response(client)

        except IntegrityError as exc:
            self.db.rollback()

            raise DuplicateClientException(
                "Client or client code already exists"
            ) from exc

        except Exception:
            self.db.rollback()
            raise

    def delete_client(
        self,
        client_id: UUID,
        current_user: User,
    ) -> str:

        assert_client_writable(self.db, current_user, client_id)
        client = self.repository.get_by_id(client_id)

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        try:
            # ---------------------------------------------
            # Capture original state BEFORE deletion
            # ---------------------------------------------
            previous_dict = model_to_audit_dict(client)

            previous_value = json.dumps(
                previous_dict,
                default=str,
            )

            # ---------------------------------------------
            # Generate deleted client code
            # ---------------------------------------------
            original_code = client.client_code

            suffix = "_deleted"

            deleted_code = (
                f"{original_code[:50 - len(suffix)]}"
                f"{suffix}"
            )

            existing_deleted_code = (
                self.repository.get_by_code_any(
                    deleted_code
                )
            )

            if (
                existing_deleted_code
                and existing_deleted_code.id != client.id
            ):
                unique_suffix = (
                    f"_deleted_{client.id.hex[:8]}"
                )

                deleted_code = (
                    f"{original_code[:50 - len(unique_suffix)]}"
                    f"{unique_suffix}"
                )

            # ---------------------------------------------
            # Soft delete
            # ---------------------------------------------
            client.client_code = deleted_code

            client.email = append_deleted_suffix(
                client.email
            )

            client.phone = append_deleted_suffix(
                client.phone
            )

            self.repository.soft_delete(client)

            # ---------------------------------------------
            # Audit log - DELETE
            # ---------------------------------------------
            self.audit_service.save_log(
                message=(
                    f"Client {client_id} "
                    f"deleted successfully"
                ),
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="CLIENT_MANAGEMENT",
                entity_type="CLIENT",
                entity_id=client.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()

            return "Client deleted successfully"

        except Exception:
            self.db.rollback()
            raise

    def create_contact(
        self,
        client_id: UUID,
        data: ContactCreate,
        current_user: User,
    ) -> ContactResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        client = self.repository.get_by_id(
            client_id
        )

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        try:
            now = utc_now()

            contact = Contact(
                id=generate_uuid(),
                client_id=client_id,
                name=data.name,
                designation=data.designation,
                email=data.email,
                country_code=data.country_code,
                phone=data.phone,
                is_primary=data.is_primary,
                created_at=now,
                updated_at=now,
                is_deleted=False,
                deleted_at=None,
            )

            contact = self.repository.create_contact(
                contact
            )

            self.db.commit()
            self.db.refresh(contact)

            return self._contact_to_response(
                contact
            )

        except Exception:
            self.db.rollback()
            raise

    def list_contacts(
        self,
        client_id: UUID,
        current_user: User,
    ) -> list[ContactResponse]:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        client = self.repository.get_by_id(
            client_id
        )

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        contacts = self.repository.list_contacts(
            client_id
        )

        return [
            self._contact_to_response(contact)
            for contact in contacts
        ]

    def get_contact(
        self,
        client_id: UUID,
        contact_id: UUID,
        current_user: User,
    ) -> ContactResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        client = self.repository.get_by_id(
            client_id
        )

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        contact = self.repository.get_contact_by_id(
            client_id,
            contact_id,
        )

        if not contact:
            raise ClientNotFoundException(
                f"Contact '{contact_id}' not found"
            )

        return self._contact_to_response(
            contact
        )

    def update_contact(
        self,
        client_id: UUID,
        contact_id: UUID,
        data: ContactUpdate,
        current_user: User,
    ) -> ContactResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        client = self.repository.get_by_id(
            client_id
        )

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        contact = self.repository.get_contact_by_id(
            client_id,
            contact_id,
        )

        if not contact:
            raise ClientNotFoundException(
                f"Contact '{contact_id}' not found"
            )

        update_data = data.model_dump(
            exclude_unset=True
        )

        # For partial updates, validate the resulting pair using the existing
        # stored value for whichever field was not supplied in this request.
        if "phone" in update_data or "country_code" in update_data:
            effective_phone = update_data.get("phone", contact.phone)
            effective_country_code = update_data.get(
                "country_code",
                contact.country_code,
            )

            # If an old record stores a full E.164 phone and the matching
            # country_code is now supplied, normalize it to the local number.
            if (
                effective_phone
                and effective_country_code
                and effective_phone.startswith(effective_country_code)
            ):
                effective_phone = effective_phone[len(effective_country_code):]
                update_data["phone"] = effective_phone

            try:
                normalized_phone = _normalize_contact_phone(
                    effective_phone,
                    effective_country_code,
                )
            except ValueError as exc:
                raise AppException(
                    message=str(exc),
                    status_code=400,
                ) from exc

            if effective_phone is not None:
                update_data["phone"] = normalized_phone

        try:
            for field, value in update_data.items():
                setattr(
                    contact,
                    field,
                    value,
                )

            self.repository.update_contact(
                contact
            )

            self.db.commit()
            self.db.refresh(contact)

            return self._contact_to_response(
                contact
            )

        except Exception:
            self.db.rollback()
            raise

    def delete_contact(
        self,
        client_id: UUID,
        contact_id: UUID,
        current_user: User,
    ) -> None:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        client = self.repository.get_by_id(
            client_id
        )

        if not client:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

        contact = self.repository.get_contact_by_id(
            client_id,
            contact_id,
        )

        if not contact:
            raise ClientNotFoundException(
                f"Contact '{contact_id}' not found"
            )

        try:
            contact.email = append_deleted_suffix(contact.email)
            contact.phone = append_deleted_suffix(contact.phone)
            self.repository.soft_delete_contact(
                contact
            )

            self.db.commit()

        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _contact_to_response(
        contact: Contact,
    ) -> ContactResponse:

        return ContactResponse(
            id=contact.id,
            client_id=contact.client_id,
            name=contact.name,
            designation=contact.designation,
            email=contact.email,
            country_code=contact.country_code,
            phone=contact.phone,
            is_primary=contact.is_primary,
            is_deleted=contact.is_deleted,

            deleted_at=to_timezone(
                contact.deleted_at,
                contact.client.timezone,
            ),

            created_at=to_timezone(
                contact.created_at,
                contact.client.timezone,
            ),

            updated_at=to_timezone(
                contact.updated_at,
                contact.client.timezone,
            ),
        )

    @staticmethod
    def _to_response(
        client: Client,
    ) -> ClientResponse:

        return ClientResponse(
            id=client.id,

            # New Customer fields
            client_code=client.client_code,
            name=client.name,
            industry=client.industry,
            status=client.status,
            service_model=client.service_model,
            health=client.health,

            # Existing Client fields
            email=client.email,
            country_code=client.country_code,
            gstin=client.gstin,
            pan=client.pan,
            phone=client.phone,
            company_registered_address=client.address,
            city=client.city,
            state=client.state,
            country=client.country,
            pin_zip_code=client.postal_code,
            timezone=client.timezone,

            # Existing soft-delete fields
            is_deleted=client.is_deleted,

            deleted_at=to_timezone(
                client.deleted_at,
                client.timezone,
            ),

            # Existing timestamps
            created_at=to_timezone(
                client.created_at,
                client.timezone,
            ),

            updated_at=to_timezone(
                client.updated_at,
                client.timezone,
            ),
        )


    @staticmethod
    def _to_list_response(
        client: Client,
        permitted_sites: set[UUID] | None = None,
        include_contract: bool = True,
    ) -> ClientListResponse:

        # ---------------------------------------------
        # Active sites and assets
        # ---------------------------------------------
        active_sites = [
            site
            for site in client.sites
            if not site.is_deleted and (permitted_sites is None or site.id in permitted_sites)
        ]

        asset_count = sum(
            len(
                [
                    asset
                    for asset in site.assets
                    if not asset.is_deleted
                ]
            )
            for site in active_sites
        )

        # ---------------------------------------------
        # Client has one contract as of now
        # ---------------------------------------------
        active_contracts = [
            contract
            for contract in client.contracts
            if not contract.is_deleted and include_contract
        ]

        contract = (
            active_contracts[0]
            if active_contracts
            else None
        )

        contract_number = None
        annual_value = None
        currency = None
        contract_status = None
        inspection_frequency = None

        if contract:
            contract_number = contract.contract_number
            annual_value = contract.annual_value
            currency = contract.currency
            contract_status = contract.status
            inspection_frequency = contract.inspection_frequency

            

        return ClientListResponse(
            id=client.id,
            client_code=client.client_code,
            name=client.name,
            industry=client.industry,
            status=client.status,
            service_model=client.service_model,
            site_count=len(active_sites),
            asset_count=asset_count,
            contract_number=contract_number,
            annual_value=annual_value,
            currency=currency,
            contract_status=contract_status,
            inspection_frequency=inspection_frequency,
            health=client.health,
        )