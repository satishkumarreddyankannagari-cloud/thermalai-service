from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.clients.schemas import (
    ClientCreate,
    ClientResponse,
    ClientListResponse,
    ClientUpdate,
    ContactCreate,
    ContactResponse,
    ContactUpdate,
    ClientDetailResponse,
    DeleteClientResponse,
    ClientOptionResponse,
    DashboardSummaryResponse,
)
from app.modules.clients.service import ClientService
from app.modules.users.models import User


router = APIRouter(
    prefix="/api/clients",
    tags=["Client Onboarding"],
)


@router.post(
    "",
    response_model=ClientResponse,
    status_code=201,
)
def create_client(
    payload: ClientCreate,
    request: Request,
    current_user: User = Depends(require_permission("CLIENTS_CREATE")),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.create_client(
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.get(
    "",
    response_model=list[ClientListResponse],
)
def list_clients(
    current_user: User = Depends(
        require_permission("CLIENTS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.list_clients(
        current_user=current_user,
    )
@router.get(
    "/options",
    response_model=list[ClientOptionResponse],
)
def list_client_options(
    search: str | None = None,
    current_user: User = Depends(
        require_permission("CLIENT_OPTIONS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ClientService(db).list_client_options(
        current_user=current_user,
        search=search,
    )

@router.get(
    "/search",
    response_model=list[ClientResponse],
)
def search_clients(
    search: str = Query(..., min_length=1),
    current_user: User = Depends(require_permission("CLIENTS_SEARCH_VIEW")),
    db: Session = Depends(get_db),
):
    return ClientService(db).search_clients(
        current_user=current_user,
        search=search,
    )

@router.get(
    "/dashboard-summary",
    response_model=DashboardSummaryResponse,
)
def get_dashboard_summary(
    current_user: User = Depends(
        require_permission("DASHBOARD_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ClientService(db).get_dashboard_summary(
        current_user=current_user,
    )

@router.get(
    "/{client_id}/details",
    response_model=ClientDetailResponse,
)
def get_client_detail(
    client_id: UUID,
    current_user: User = Depends(
        require_permission("CLIENTS_DETAILS_VIEW_2")
    ),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.get_client_detail(
        client_id=client_id,
        current_user=current_user,
    )


@router.get(
    "/{client_id}",
    response_model=ClientResponse,
)
def get_client(
    client_id: UUID,
    current_user: User = Depends(
        require_permission("CLIENTS_DETAILS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.get_client(
        client_id=client_id,
        current_user=current_user,
    )


@router.post(
    "/{client_id}/contacts",
    response_model=ContactResponse,
    status_code=201,
)
def create_contact(
    client_id: UUID,
    payload: ContactCreate,
    current_user: User = Depends(
        require_permission("CLIENT_CONTACTS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.create_contact(
        client_id=client_id,
        data=payload,
        current_user=current_user,
    )


@router.get(
    "/{client_id}/contacts",
    response_model=list[ContactResponse],
)
def list_contacts(
    client_id: UUID,
    current_user: User = Depends(
        require_permission("CLIENT_CONTACTS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.list_contacts(
        client_id=client_id,
        current_user=current_user,
    )

@router.get(
    "/{client_id}/contacts/{contact_id}",
    response_model=ContactResponse,
)
def get_contact(
    client_id: UUID,
    contact_id: UUID,
    current_user: User = Depends(
        require_permission("CLIENTS_CONTACTS_DETAILS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.get_contact(
        client_id=client_id,
        contact_id=contact_id,
        current_user=current_user,
    )

@router.put(
    "/{client_id}/contacts/{contact_id}",
    response_model=ContactResponse,
)
def update_contact(
    client_id: UUID,
    contact_id: UUID,
    payload: ContactUpdate,
    current_user: User = Depends(
        require_permission("CLIENT_CONTACTS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.update_contact(
        client_id=client_id,
        contact_id=contact_id,
        data=payload,
        current_user=current_user,
    )


@router.delete(
    "/{client_id}",
    response_model=DeleteClientResponse,
    status_code=200,
)
def delete_client(
    client_id: UUID,
    current_user: User = Depends(require_permission("CLIENTS_DELETE")),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    message = service.delete_client(
        client_id=client_id,
        current_user=current_user,
    )

    return DeleteClientResponse(message=message)



@router.put(
    "/{client_id}",
    response_model=ClientResponse,
)
def update_client(
    client_id: UUID,
    payload: ClientUpdate,
    request: Request,
    current_user: User = Depends(require_permission("CLIENTS_UPDATE")),
    db: Session = Depends(get_db),
):
    service = ClientService(db)

    return service.update_client(
        client_id=client_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )