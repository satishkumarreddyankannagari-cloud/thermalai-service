from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from sqlalchemy.orm import Session
from app.modules.upload_policies.service import validate_and_scan_upload
from app.core.database import get_db
from app.core.dependencies import require_permission
from app.modules.contract_sla.schemas import (
    ContractCreate,
    ContractResponse,
    ContractUpdate,
    SLACreate,
    SLAResponse,
    SLAUpdate,
    DeleteContractResponse,
    DeleteSLAResponse,
    ContractDocumentResponse,
    ContractOptionResponse,
    DeleteContractDocumentResponse,
)
from app.modules.contract_sla.service import ContractSLAService
from app.modules.users.models import User
import hashlib
from fastapi import File, HTTPException, Query, Request, UploadFile, Depends
from sqlalchemy.orm import Session


router = APIRouter(
    prefix="/api/clients/{client_id}/contracts",
    tags=["Contract & SLA"],
)


# =========================================================
# CONTRACT
# =========================================================

@router.post("", response_model=ContractResponse, status_code=201)
def create_contract(
    client_id: UUID,
    payload: ContractCreate,
    request: Request,
    current_user: User = Depends(
        require_permission("CONTRACTS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).create_contract(
        client_id=client_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.get("", response_model=list[ContractResponse])
def list_contracts(
    client_id: UUID,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(
        require_permission("CONTRACTS_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).list_contracts(
        client_id=client_id,
        current_user=current_user,
        offset=offset,
        limit=limit,
    )


@router.get("/options", response_model=list[ContractOptionResponse])
def list_contract_options(
    client_id: UUID,
    current_user: User = Depends(
        require_permission("CONTRACT_OPTIONS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).list_contract_options(
        client_id=client_id,
        current_user=current_user,
    )


@router.get("/{contract_id}", response_model=ContractResponse)
def get_contract(
    client_id: UUID,
    contract_id: UUID,
    current_user: User = Depends(
        require_permission("CONTRACTS_DETAILS_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).get_contract(
        client_id=client_id,
        contract_id=contract_id,
        current_user=current_user,
    )


@router.put("/{contract_id}", response_model=ContractResponse)
def update_contract(
    client_id: UUID,
    contract_id: UUID,
    payload: ContractUpdate,
    request: Request,
    current_user: User = Depends(
        require_permission("CONTRACTS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).update_contract(
        client_id=client_id,
        contract_id=contract_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.delete(
    "/{contract_id}",
    response_model=DeleteContractResponse,
    status_code=200,
)
def delete_contract(
    client_id: UUID,
    contract_id: UUID,
    current_user: User = Depends(
        require_permission("CONTRACTS_DELETE")
    ),
    db: Session = Depends(get_db),
):
    ContractSLAService(db).delete_contract(
        client_id=client_id,
        contract_id=contract_id,
        current_user=current_user,
    )

    return DeleteContractResponse(
        message="Contract deleted successfully"
    )


# =========================================================
# SLA
# =========================================================

@router.post(
    "/{contract_id}/sla",
    response_model=SLAResponse,
    status_code=201,
)
def create_sla(
    client_id: UUID,
    contract_id: UUID,
    payload: SLACreate,
    request: Request,
    current_user: User = Depends(
        require_permission("SLA_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).create_sla(
        client_id=client_id,
        contract_id=contract_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.get(
    "/{contract_id}/sla",
    response_model=list[SLAResponse],
)
def list_slas(
    client_id: UUID,
    contract_id: UUID,
    current_user: User = Depends(
        require_permission("SLA_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).list_slas(
        client_id=client_id,
        contract_id=contract_id,
        current_user=current_user,
    )


@router.put(
    "/{contract_id}/sla/{sla_id}",
    response_model=SLAResponse,
)
def update_sla(
    client_id: UUID,
    contract_id: UUID,
    sla_id: UUID,
    payload: SLAUpdate,
    request: Request,
    current_user: User = Depends(
        require_permission("SLA_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).update_sla(
        client_id=client_id,
        contract_id=contract_id,
        sla_id=sla_id,
        data=payload,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.delete(
    "/{contract_id}/sla/{sla_id}",
    response_model=DeleteSLAResponse,
    status_code=200,
)
def delete_sla(
    client_id: UUID,
    contract_id: UUID,
    sla_id: UUID,
    current_user: User = Depends(
        require_permission("SLA_DELETE")
    ),
    db: Session = Depends(get_db),
):
    ContractSLAService(db).delete_sla(
        client_id=client_id,
        contract_id=contract_id,
        sla_id=sla_id,
        current_user=current_user,
    )

    return DeleteSLAResponse(
        message="SLA deleted successfully"
    )


# =========================================================
# CONTRACT DOCUMENTS
# =========================================================
@router.post(
    "/{contract_id}/documents",
    response_model=ContractDocumentResponse,
    status_code=201,
)
async def upload_contract_document(
    client_id: UUID,
    contract_id: UUID,
    request: Request,
    document_name: str = Query(
        ...,
        min_length=1,
        max_length=255,
    ),
    file: UploadFile = File(...),
    current_user: User = Depends(
        require_permission("CONTRACT_DOCUMENTS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    # 1. Scan before processing or storing the document.
    await validate_and_scan_upload(db, file, "CONTRACT_DOCUMENT")

    # 2. Read the file to calculate its SHA-256 hash.
    await file.seek(0)
    file_data = await file.read()

    if not file_data:
        raise HTTPException(
            status_code=400,
            detail="The uploaded file is empty.",
        )

    scan_sha256 = hashlib.sha256(file_data).hexdigest()

    # 3. Reset the file before passing it to the existing service.
    await file.seek(0)

    # 4. Keep the existing service flow unchanged.
    return await ContractSLAService(db).upload_contract_document(
        client_id=client_id,
        contract_id=contract_id,
        document_name=document_name,
        file=file,
        trace_id=request.state.trace_id,
        current_user=current_user,
    )


@router.get(
    "/{contract_id}/documents",
    response_model=list[ContractDocumentResponse],
)
def list_contract_documents(
    client_id: UUID,
    contract_id: UUID,
    current_user: User = Depends(
        require_permission("CONTRACT_DOCUMENTS_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).list_contract_documents(
        client_id=client_id,
        contract_id=contract_id,
        current_user=current_user,
    )



@router.get(
    "/{contract_id}/documents/{document_id}/preview",
)
def preview_contract_document(
    client_id: UUID,
    contract_id: UUID,
    document_id: UUID,
    current_user: User = Depends(
        require_permission("CONTRACT_DOCUMENTS_PREVIEW_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).preview_contract_document(
        client_id=client_id,
        contract_id=contract_id,
        document_id=document_id,
        current_user=current_user,
    )




@router.get(
    "/{contract_id}/documents/{document_id}/download",
)
def download_contract_document(
    client_id: UUID,
    contract_id: UUID,
    document_id: UUID,
    current_user: User = Depends(
        require_permission("CONTRACT_DOCUMENTS_DOWNLOAD")
    ),
    db: Session = Depends(get_db),
):
    return ContractSLAService(db).download_contract_document(
        client_id=client_id,
        contract_id=contract_id,
        document_id=document_id,
        current_user=current_user,
    )



@router.delete(
    "/{contract_id}/documents/{document_id}",
    response_model=DeleteContractDocumentResponse,
    status_code=200,
)
def delete_contract_document(
    client_id: UUID,
    contract_id: UUID,
    document_id: UUID,
    current_user: User = Depends(
        require_permission("CONTRACT_DOCUMENTS_DELETE")
    ),
    db: Session = Depends(get_db),
):
    ContractSLAService(db).delete_contract_document(
        client_id=client_id,
        contract_id=contract_id,
        document_id=document_id,
        current_user=current_user,
    )

    return DeleteContractDocumentResponse(
        message="Document deleted successfully"
    )