from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.modules.contract_sla.models import (
    Contract,
    SLA,
)
from sqlalchemy import select, func
from app.modules.files.models import FileMaster
from app.common.file_constants import FileParentType, FilePurpose



class ContractRepository:

    def __init__(self, db: Session):
        self.db = db

    def create(self, contract: Contract) -> Contract:
        self.db.add(contract)
        self.db.flush()
        return contract

    def get_by_id(self, contract_id: UUID) -> Contract | None:
        statement = select(Contract).where(
            Contract.id == contract_id,
            Contract.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_by_client_id(
        self,
        client_id: UUID,
    ) -> Contract | None:
        """
        Retrieve the non-deleted contract for a client.

        Current business assumption:
        One client has only one contract.
        """
        statement = select(Contract).where(
            Contract.client_id == client_id,
            Contract.is_deleted.is_(False),
        )

        return self.db.scalar(statement)

    def get_by_client_and_number(
        self,
        client_id: UUID,
        contract_number: str,
    ) -> Contract | None:
        statement = select(Contract).where(
            Contract.client_id == client_id,
            Contract.contract_number == contract_number,
            Contract.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def list_by_client(
        self,
        client_id: UUID,
        offset: int = 0,
        limit: int = 100,
    ) -> list[Contract]:
        statement = (
            select(Contract)
            .where(
                Contract.client_id == client_id,
                Contract.is_deleted.is_(False),
            )
            .order_by(Contract.id.desc())
            .offset(offset)
            .limit(limit)
        )

        return list(self.db.scalars(statement).all())

    def list_options_by_client(
        self,
        client_id: UUID,
    ) -> list[Contract]:
        statement = (
            select(Contract)
            .where(
                Contract.client_id == client_id,
                Contract.is_deleted.is_(False),
            )
            .order_by(Contract.contract_number.asc())
        )

        return list(self.db.scalars(statement).all())

    def update(self, contract: Contract) -> Contract:
        contract.updated_at = utc_now()
        self.db.flush()
        return contract

    def soft_delete(self, contract: Contract) -> Contract:
        contract.is_deleted = True
        contract.deleted_at = utc_now()
        contract.updated_at = utc_now()
        self.db.flush()
        return contract


class SLARepository:

    def __init__(self, db: Session):
        self.db = db

    def create(self, sla: SLA) -> SLA:
        self.db.add(sla)
        self.db.flush()
        return sla

    def get_by_id(self, sla_id: UUID) -> SLA | None:
        statement = select(SLA).where(
            SLA.id == sla_id,
            SLA.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_by_contract_id(
        self,
        contract_id: UUID,
    ) -> SLA | None:
        """
        Retrieve the non-deleted SLA for a contract.

        Current business assumption:
        One contract has only one SLA.
        """
        statement = select(SLA).where(
            SLA.contract_id == contract_id,
            SLA.is_deleted.is_(False),
        )

        return self.db.scalar(statement)

    def list_by_contract(
        self,
        contract_id: UUID,
    ) -> list[SLA]:
        statement = (
            select(SLA)
            .where(
                SLA.contract_id == contract_id,
                SLA.is_deleted.is_(False),
            )
            .order_by(SLA.id.desc())
        )

        return list(self.db.scalars(statement).all())

    def update(self, sla: SLA) -> SLA:
        sla.updated_at = utc_now()
        self.db.flush()
        return sla

    def soft_delete(self, sla: SLA) -> SLA:
        sla.is_deleted = True
        sla.deleted_at = utc_now()
        sla.updated_at = utc_now()
        self.db.flush()
        return sla

class ContractDocumentRepository:
    def __init__(self, db):
        self.db = db

    def count_by_contract(self, contract_id):
        statement = select(func.count()).select_from(FileMaster).where(
            FileMaster.parent_type == FileParentType.CONTRACTS,
            FileMaster.parent_id == contract_id,
            FileMaster.purpose == FilePurpose.CONTRACT_DOCUMENT.value,
            FileMaster.is_deleted.is_(False),
        )
        return self.db.scalar(statement) or 0

    def create(self, document):
        self.db.add(document)
        self.db.flush()
        return document

    def list_by_contract(self, contract_id):
        statement = select(FileMaster).where(
            FileMaster.parent_type == FileParentType.CONTRACTS,
            FileMaster.parent_id == contract_id,
            FileMaster.purpose == FilePurpose.CONTRACT_DOCUMENT.value,
            FileMaster.is_deleted.is_(False),
        )
        return self.db.scalars(statement).all()

    def get_by_id(self, contract_id, document_id):
        statement = select(FileMaster).where(
            FileMaster.id == document_id,
            FileMaster.parent_type == FileParentType.CONTRACTS,
            FileMaster.parent_id == contract_id,
            FileMaster.purpose == FilePurpose.CONTRACT_DOCUMENT.value,
            FileMaster.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def soft_delete(self, document: FileMaster) -> FileMaster:
        now = utc_now()
        document.is_deleted = True
        document.deleted_at = now
        document.updated_at = now
        self.db.flush()
        return document