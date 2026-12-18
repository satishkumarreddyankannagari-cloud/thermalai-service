import json

from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import (
    calculate_changes,
    model_to_audit_dict,
)

from pathlib import Path
from uuid import UUID, uuid4
from fastapi import UploadFile
from fastapi.responses import StreamingResponse
from app.core.minio_client import (
    upload_file,
    get_file,
    delete_file,
)
from app.modules.files.models import FileMaster
from app.modules.upload_policies.service import validate_upload_bytes
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.utils import generate_uuid, to_timezone, utc_now
from app.core.access import assert_client_visible
from app.core.exceptions import (
    AppException,
    ClientNotFoundException,
    DuplicateContractException,
    ContractNotFoundException,
    SLANotFoundException,
)
from app.modules.clients.repository import ClientRepository
from app.modules.contract_sla.models import (
    Contract,
    SLA,
    )
from app.modules.contract_sla.repository import (
    ContractRepository,
    SLARepository,
    ContractDocumentRepository
    )
from app.modules.contract_sla.schemas import (
    ContractCreate,
    ContractResponse,
    ContractOptionResponse,
    ContractUpdate,
    SLACreate,
    SLAResponse,
    SLAUpdate,
    ContractDocumentResponse,
)
from app.modules.users.models import User
from app.common.file_constants import FileParentType, FilePurpose
from app.modules.files.file_metadata_service import FileMetadataService

class ContractSLAService:

    def __init__(self, db: Session):
        self.db = db
        self.sla_repository = SLARepository(db)
        self.contract_repository = ContractRepository(db)
        self.client_repository = ClientRepository(db)
        self.document_repository = ContractDocumentRepository(db)
        self.audit_service = ApplicationLogService(db)

    def _validate_client(self, client_id: UUID) -> None:
        client = self.client_repository.get_by_id(client_id)
        if client is None:
            raise ClientNotFoundException(
                f"Client '{client_id}' not found"
            )

    def _get_owned_contract(
        self,
        client_id: UUID,
        contract_id: UUID,
    ) -> Contract:

        contract = self.contract_repository.get_by_id(contract_id)

        if contract is None:
            raise ContractNotFoundException(
                f"Contract '{contract_id}' not found"
            )

        if contract.client_id != client_id:
            raise ContractNotFoundException(
                f"Contract '{contract_id}' does not belong "
                f"to client '{client_id}'"
            )

        return contract

    def create_contract(
        self,
        client_id: UUID,
        data: ContractCreate,
        trace_id: str,
        current_user: User
    ) -> ContractResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )
        self._validate_client(client_id)

        if data.end_date < data.start_date:
            raise AppException(
                "Contract end_date cannot be before start_date",
                status_code=400,
            )

        existing = self.contract_repository.get_by_client_and_number(
            client_id,
            data.contract_number,
        )

        if existing:
            raise DuplicateContractException(
                f"Contract '{data.contract_number}' already exists "
                f"for client '{client_id}'"
            )

        try:
            now = utc_now()

            contract = Contract(
                id=generate_uuid(),
                client_id=client_id,
                contract_number=data.contract_number,
                status=data.status,
                start_date=data.start_date,
                end_date=data.end_date,
                annual_value=data.annual_value,
                currency=data.currency,
                inspection_frequency=data.inspection_frequency,
                is_deleted=False,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )

            self.contract_repository.create(contract)

            # Audit log - CREATE
            latest_value = json.dumps(
                model_to_audit_dict(contract),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Contract {contract.contract_number} created successfully",
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="CONTRACT_SLA",
                entity_type="CONTRACT",
                entity_id=contract.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(contract)

            return ContractResponse.model_validate(contract)

        except IntegrityError as exc:
            self.db.rollback()
            raise DuplicateContractException(
                "Contract could not be created because "
                "of a database constraint."
            ) from exc
        except Exception:
            self.db.rollback()
            raise

    def list_contracts(
        self,
        client_id: UUID,
        current_user: User,
        offset: int = 0,
        limit: int = 100,
    ) -> list[ContractResponse]:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )
        self._validate_client(client_id)

        contracts = self.contract_repository.list_by_client(
            client_id,
            offset,
            limit,
        )

        return [
            ContractResponse.model_validate(contract)
            for contract in contracts
        ]

    def list_contract_options(
        self,
        client_id: UUID,
        current_user: User,
    ) -> list[ContractOptionResponse]:
        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        self._validate_client(client_id)

        contracts = self.contract_repository.list_options_by_client(
            client_id
        )

        return [
            ContractOptionResponse.model_validate(contract)
            for contract in contracts
        ]

    def get_contract(
        self,
        client_id: UUID,
        contract_id: UUID,
        current_user: User,
    ) -> ContractResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        contract = self._get_owned_contract(
            client_id,
            contract_id,
        )

        return ContractResponse.model_validate(contract)

    def update_contract(
        self,
        client_id: UUID,
        contract_id: UUID,
        data: ContractUpdate,
        trace_id: str,
        current_user: User
    ) -> ContractResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )
        contract = self._get_owned_contract(
            client_id,
            contract_id,
        )

        update_data = data.model_dump(exclude_unset=True)

        if "contract_number" in update_data:
            existing = (
                self.contract_repository.get_by_client_and_number(
                    client_id,
                    update_data["contract_number"],
                )
            )
            if existing and existing.id != contract.id:
                raise DuplicateContractException(
                    f"Contract '{update_data['contract_number']}' "
                    "already exists"
                )

        new_start = update_data.get(
            "start_date",
            contract.start_date,
        )
        new_end = update_data.get(
            "end_date",
            contract.end_date,
        )

        if new_end < new_start:
            raise AppException(
                "Contract end_date cannot be before start_date",
                status_code=400,
            )

        try:
            # Capture previous state BEFORE updating
            previous_value = json.dumps(
                model_to_audit_dict(contract),
                default=str,
            )

            for field, value in update_data.items():
                setattr(contract, field, value)

            self.contract_repository.update(contract)

            # Capture latest state AFTER updating
            latest_value = json.dumps(
                model_to_audit_dict(contract),
                default=str,
            )

            changes = calculate_changes(
                previous_value,
                latest_value,
            )

            # Audit log - UPDATE
            self.audit_service.save_log(
                message=f"Contract {contract.contract_number} updated successfully",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="CONTRACT_SLA",
                entity_type="CONTRACT",
                entity_id=contract.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(contract)

            return ContractResponse.model_validate(contract)

        except IntegrityError as exc:
            self.db.rollback()
            raise DuplicateContractException(
                "Contract could not be updated because "
                "of a database constraint."
            ) from exc
        except Exception:
            self.db.rollback()
            raise

    def delete_contract(
        self,
        client_id: UUID,
        contract_id: UUID,
        current_user: User
    ) -> None:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )
        contract = self._get_owned_contract(
            client_id,
            contract_id,
        )

        try:
            # Capture original state BEFORE deletion
            previous_value = json.dumps(
                model_to_audit_dict(contract),
                default=str,
            )

            self.contract_repository.soft_delete(contract)

            # Audit log - DELETE
            self.audit_service.save_log(
                message=f"Contract {contract.contract_number} deleted successfully",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="CONTRACT_SLA",
                entity_type="CONTRACT",
                entity_id=contract.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def create_sla(
        self,
        client_id: UUID,
        contract_id: UUID,
        data: SLACreate,
        trace_id: str,
        current_user: User
    ) -> SLAResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )
        contract = self._get_owned_contract(
            client_id,
            contract_id,
        )

        try:
            now = utc_now()

            sla = SLA(
                id=generate_uuid(),
                contract_id=contract.id,
                time_to_accept=data.time_to_accept,
                time_to_visit=data.time_to_visit,
                time_to_report=data.time_to_report,
                is_deleted=False,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )

            self.sla_repository.create(sla)

            # Audit log - CREATE
            latest_value = json.dumps(
                model_to_audit_dict(sla),
                default=str,
            )

            self.audit_service.save_log(
                message=f"SLA {sla.id} created successfully",
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="CONTRACT_SLA",
                entity_type="SLA",
                entity_id=sla.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(sla)

            return SLAResponse.model_validate(sla)

        except Exception:
            self.db.rollback()
            raise

    def list_slas(
        self,
        client_id: UUID,
        contract_id: UUID,
        current_user: User,
    ) -> list[SLAResponse]:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        self._get_owned_contract(
            client_id,
            contract_id,
        )

        slas = self.sla_repository.list_by_contract(contract_id)

        return [
            SLAResponse.model_validate(sla)
            for sla in slas
        ]

    def update_sla(
        self,
        client_id: UUID,
        contract_id: UUID,
        sla_id: UUID,
        data: SLAUpdate,
        trace_id: str,
        current_user: User
    ) -> SLAResponse:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )
        self._get_owned_contract(
            client_id,
            contract_id,
        )

        sla = self.sla_repository.get_by_id(sla_id)

        if sla is None or sla.contract_id != contract_id:
            raise SLANotFoundException(
                f"SLA '{sla_id}' not found"
            )

        update_data = data.model_dump(exclude_unset=True)

        try:
            # Capture previous state BEFORE updating
            previous_value = json.dumps(
                model_to_audit_dict(sla),
                default=str,
            )

            for field, value in update_data.items():
                setattr(sla, field, value)

            self.sla_repository.update(sla)

            # Capture latest state AFTER updating
            latest_value = json.dumps(
                model_to_audit_dict(sla),
                default=str,
            )

            changes = calculate_changes(
                previous_value,
                latest_value,
            )

            # Audit log - UPDATE
            self.audit_service.save_log(
                message=f"SLA {sla.id} updated successfully",
                user_name=current_user.email,
                operation=OperationType.UPDATE,
                module="CONTRACT_SLA",
                entity_type="SLA",
                entity_id=sla.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(sla)

            return SLAResponse.model_validate(sla)

        except Exception:
            self.db.rollback()
            raise


    def delete_sla(
        self,
        client_id: UUID,
        contract_id: UUID,
        sla_id: UUID,
        current_user: User
    ) -> None:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )
        self._get_owned_contract(
            client_id,
            contract_id,
        )

        sla = self.sla_repository.get_by_id(sla_id)

        if sla is None or sla.contract_id != contract_id:
            raise SLANotFoundException(
                f"SLA '{sla_id}' not found"
            )

        try:
            # Capture original state BEFORE deletion
            previous_value = json.dumps(
                model_to_audit_dict(sla),
                default=str,
            )

            self.sla_repository.soft_delete(sla)

            # Audit log - DELETE
            self.audit_service.save_log(
                message=f"SLA {sla.id} deleted successfully",
                user_name=current_user.email,
                operation=OperationType.DELETE,
                module="CONTRACT_SLA",
                entity_type="SLA",
                entity_id=sla.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()

        except Exception:
            self.db.rollback()
            raise

    async def upload_contract_document(
        self,
        client_id: UUID,
        contract_id: UUID,
        document_name: str,
        file: UploadFile,
        trace_id: str,
        current_user: User
    ) -> ContractDocumentResponse:

        # ---------------------------------------------
        # 1. Verify client -> contract relationship
        # ---------------------------------------------
        contract = self._get_owned_contract(
            client_id=client_id,
            contract_id=contract_id,
        )

        # ---------------------------------------------
        # 2. Maximum 5 documents per contract
        # ---------------------------------------------
        document_count = self.document_repository.count_by_contract(
            contract.id
        )

        if document_count >= 5:
            raise AppException(
                "Maximum 5 documents are allowed for a contract.",
                status_code=400,
            )

        # ---------------------------------------------
        # 3. Validate document name
        # ---------------------------------------------
        document_name = document_name.strip()

        if not document_name:
            raise AppException(
                "Document name is required.",
                status_code=400,
            )

        if len(document_name) > 255:
            raise AppException(
                "Document name cannot exceed 255 characters.",
                status_code=400,
            )

        # ---------------------------------------------
        # 4. Validate file name
        # ---------------------------------------------
        original_name = Path(
            file.filename or ""
        ).name

        if not original_name:
            raise AppException(
                "File name is required.",
                status_code=400,
            )

        extension = Path(
            original_name
        ).suffix.lower()

        # ---------------------------------------------
        # 5. Read and validate uploaded file
        # ---------------------------------------------
        file_data = await file.read()

        if not file_data:
            raise AppException(
                "Uploaded file is empty.",
                status_code=400,
            )

        validate_upload_bytes(
            self.db,
            file_name=original_name,
            content_type=file.content_type,
            content=file_data,
            category_key="CONTRACT_DOCUMENT",
        )
        file_size = len(file_data)

        # ---------------------------------------------
        # 7. Create Contract-specific MinIO path
        # ---------------------------------------------
        object_name = (
            f"contracts/"
            f"{uuid4()}_{original_name}"
        )

        try:
            from io import BytesIO

            # -----------------------------------------
            # 8. Upload actual file to MinIO
            # -----------------------------------------
            upload_file(
                file_object=BytesIO(file_data),
                object_name=object_name,
                content_type=file.content_type,
                file_size=file_size,
            )

            # -----------------------------------------
            # 9. Store only document reference in DB
            # -----------------------------------------
            now = utc_now()

            document = FileMetadataService.record_upload(
                self.db,
                parent_type=FileParentType.CONTRACTS,
                parent_id=contract.id,
                purpose=FilePurpose.CONTRACT_DOCUMENT.value,
                file_name=document_name,
                mime_type=file.content_type,
                file_size=file_size,
                storage_path=object_name,
                uploaded_by=current_user.id,
            )

            self.db.commit()
            self.db.refresh(document)

            return self._document_to_response(document)

        except Exception:
            self.db.rollback()

            # Remove MinIO file if DB operation fails
            try:
                delete_file(object_name)
            except Exception:
                pass

            raise

    def list_contract_documents(
        self,
        client_id: UUID,
        contract_id: UUID,
        current_user: User,
    ) -> list[ContractDocumentResponse]:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        self._get_owned_contract(
            client_id=client_id,
            contract_id=contract_id,
        )

        documents = self.document_repository.list_by_contract(
            contract_id
        )

        return [
            self._document_to_response(document)
            for document in documents
        ]

    def get_contract_document(
        self,
        client_id: UUID,
        contract_id: UUID,
        document_id: UUID,
        current_user: User,
    ) -> FileMaster:

        assert_client_visible(
            self.db,
            current_user,
            client_id,
        )

        self._get_owned_contract(
            client_id=client_id,
            contract_id=contract_id,
        )

        document = self.document_repository.get_by_id(
            contract_id,
            document_id,
        )

        if document is None:
            raise ValueError(f"Document '{document_id}' not found.")

        return document


    def delete_contract_document(
        self,
        client_id: UUID,
        contract_id: UUID,
        document_id: UUID,
        current_user: User,
    ) -> None:
        self._get_owned_contract(
            client_id=client_id,
            contract_id=contract_id,
        )

        document = self.document_repository.get_by_id(
            contract_id,
            document_id,
        )

        if document is None:
            raise ValueError(f"Document '{document_id}' not found.")

        try:
            self.document_repository.soft_delete(document)
            self.db.commit()
        except Exception:
            # Roll back database changes if the transaction fails.
            self.db.rollback()
            raise

    def _document_to_response(
        self,
        document: FileMaster,
    ) -> ContractDocumentResponse:
        return ContractDocumentResponse(
            id=document.id,
            contract_id=document.parent_id,
            document_name=document.file_name,
            document_url=document.storage_path,
            is_deleted=document.is_deleted,
            deleted_at=document.deleted_at,
            created_at=document.created_at,
            updated_at=document.updated_at,
        )

    def preview_contract_document(
        self,
        client_id: UUID,
        contract_id: UUID,
        document_id: UUID,
        current_user: User,
    ):
        self._get_owned_contract(
            client_id=client_id,
            contract_id=contract_id,
        )

        document = self.document_repository.get_by_id(
            contract_id,
            document_id,
        )

        if document is None:
            raise ValueError(f"Document '{document_id}' not found.")

        file_object = get_file(
            document.storage_path
        )

        extension = Path(
            document.storage_path
        ).suffix.lower()

        content_types = {
            ".pdf": "application/pdf",
            ".doc": "application/msword",
            ".docx": (
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document"
            ),
            ".xls": "application/vnd.ms-excel",
            ".xlsx": (
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
        }

        media_type = content_types.get(
            extension,
            "application/octet-stream",
        )

        def file_stream():
            try:
                while True:
                    chunk = file_object.read(1024 * 1024)

                    if not chunk:
                        break

                    yield chunk
            finally:
                file_object.close()
                file_object.release_conn()

        return StreamingResponse(
            file_stream(),
            media_type=media_type,
            headers={
                "Content-Disposition": (
                    f'inline; filename="{Path(document.storage_path).name}"'
                )
            },
        )



    def download_contract_document(
        self,
        client_id: UUID,
        contract_id: UUID,
        document_id: UUID,
        current_user: User,
    ):
        self._get_owned_contract(
            client_id=client_id,
            contract_id=contract_id,
        )

        document = self.document_repository.get_by_id(
            contract_id,
            document_id,
        )

        if document is None:
            raise ValueError(f"Document '{document_id}' not found.")

        file_object = get_file(
            document.storage_path
        )

        extension = Path(
            document.storage_path
        ).suffix.lower()

        content_types = {
            ".pdf": "application/pdf",
            ".doc": "application/msword",
            ".docx": (
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document"
            ),
            ".xls": "application/vnd.ms-excel",
            ".xlsx": (
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
        }

        media_type = content_types.get(
            extension,
            "application/octet-stream",
        )

        def file_stream():
            try:
                while True:
                    chunk = file_object.read(1024 * 1024)

                    if not chunk:
                        break

                    yield chunk
            finally:
                file_object.close()
                file_object.release_conn()

        return StreamingResponse(
            file_stream(),
            media_type=media_type,
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{Path(document.storage_path).name}"'
                )
            },
        )
