
from typing import Any
from uuid import UUID, uuid4
from app.common.file_constants import FileParentType, FilePurpose

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload
from app.common.utils import utc_now
from app.modules.assets.models import Asset
from app.modules.files.models import FileMaster
from app.modules.sites.models import Site
from app.modules.users.models import User


class AssetRepository:

    def __init__(self, db: Session):
        self.db = db

    def create(self, asset: Asset) -> Asset:
        self.db.add(asset)
        self.db.flush()
        return asset

    def get_by_id(self, asset_id: UUID) -> Asset | None:
        statement = select(Asset).where(
            Asset.id == asset_id,
            Asset.is_deleted.is_(False),
        )
        return self.db.scalar(statement)

    def get_by_id_including_deleted(self, asset_id: UUID) -> Asset | None:
        """Fetch an asset regardless of its active/inactive soft-delete state."""
        statement = select(Asset).where(Asset.id == asset_id)
        return self.db.scalar(statement)

    def get_by_code(self, asset_code: str) -> Asset | None:
        """Look up an asset code globally, including inactive/deleted records.

        Codes are permanently reserved once issued so they are never reused.
        """
        statement = select(Asset).where(Asset.code == asset_code)
        return self.db.scalar(statement)

    def get_by_site_and_code(
        self,
        site_id: UUID,
        asset_code: str,
    ) -> Asset | None:
        """Backward-compatible alias; asset codes are no longer site-scoped."""
        return self.get_by_code(asset_code)

    @staticmethod
    def _code_fragment(value: str | None, fallback: str, length: int = 4) -> str:
        import re

        normalized = re.sub(r"[^A-Z0-9]", "", (value or "").upper())
        return (normalized[:length] or fallback)[:length]

    def generate_asset_code(
        self,
        asset_name: str,
        site_name: str,
        prefix: str = "AST",
        max_attempts: int = 50,
    ) -> str:
        """Build a readable code with a UUID-derived six-digit suffix.

        Format: AST-{ASSET}-{SITE}-{NNNNNN}
        A database-wide unique constraint is the final concurrency guard.
        """
        clean_prefix = self._code_fragment(prefix or "AST", "AST", length=6)
        asset_part = self._code_fragment(asset_name, "ASST")
        site_part = self._code_fragment(site_name, "SITE")

        for _ in range(max_attempts):
            # Convert UUID4 entropy into a zero-padded six-digit numeric suffix.
            suffix = f"{uuid4().int % 1_000_000:06d}"
            candidate = f"{clean_prefix}-{asset_part}-{site_part}-{suffix}"
            if self.get_by_code(candidate) is None:
                return candidate

        raise RuntimeError(
            "Unable to generate an unused asset code. Please retry asset registration."
        )

    def _visible_asset_filter(self):
        return or_(
            # Manually created assets
            Asset.file_id.is_(None),

            # Imported assets appear only after successful import
            and_(
                Asset.file_id.is_not(None),
                Asset.upload_status == "SUCCESS",
            ),
        )

    def list_by_site(
        self,
        site_id: UUID,
        asset_id: UUID | None = None,
    ) -> list[Asset]:
        statement = select(Asset).where(
            Asset.site_id == site_id,
            Asset.is_deleted.is_(False),
            Asset.is_active.is_(True),
            self._visible_asset_filter(),
        )

        if asset_id is not None:
            statement = statement.where(Asset.id == asset_id)

        statement = statement.order_by(Asset.created_at.desc())
        return list(self.db.scalars(statement).all())

    def search_by_site(
        self,
        site_id: UUID,
        search: str,
    ) -> list[Asset]:
        pattern = f"%{search.strip()}%"

        statement = select(Asset).where(
            Asset.site_id == site_id,
            Asset.is_deleted.is_(False),
            Asset.is_active.is_(True),
            self._visible_asset_filter(),
            or_(
                Asset.name.ilike(pattern),
                Asset.code.ilike(pattern),
                Asset.asset_type.ilike(pattern),
                Asset.description.ilike(pattern),
            ),
        ).order_by(Asset.created_at.desc())

        return list(self.db.scalars(statement).all())

    def list_all_by_client(
        self,
        client_id: UUID,
        is_active: bool = True,
        is_deleted: bool = False,
    ) -> list[Asset]:
        statement = (
            select(Asset)
            .join(Site, Asset.site_id == Site.id)
            .where(
                Site.client_id == client_id,
                Site.is_deleted.is_(False),
                Asset.is_active.is_(is_active),
                Asset.is_deleted.is_(is_deleted),
                self._visible_asset_filter(),
            )
            .order_by(Asset.created_at.desc())
        )
        return list(self.db.scalars(statement).all())

    def search_all(
        self,
        search: str,
        asset_type: str | None = None,
        site_id: UUID | None = None,
        criticality: str | None = None,
        client_id: UUID | None = None,
        asset_type_id: UUID | None = None,
    ) -> list[Asset]:
        pattern = f"%{search.strip()}%"

        statement = (
            select(Asset)
            .outerjoin(Site, Asset.site_id == Site.id)
            .where(
                Asset.is_deleted.is_(False),
                Asset.is_active.is_(True),
                or_(Asset.site_id.is_(None), Site.is_deleted.is_(False)),
                self._visible_asset_filter(),
                or_(
                    Asset.name.ilike(pattern),
                    Asset.code.ilike(pattern),
                    Asset.asset_type.ilike(pattern),
                    Asset.description.ilike(pattern),
                    Asset.manufacturer.ilike(pattern),
                    Asset.model.ilike(pattern),
                ),
            )
        )

        if client_id is not None:
            statement = statement.where(Site.client_id == client_id)
        if asset_type is not None:
            statement = statement.where(Asset.asset_type == asset_type)
        if asset_type_id is not None:
            statement = statement.where(Asset.asset_type_id == asset_type_id)
        if site_id is not None:
            statement = statement.where(Asset.site_id == site_id)
        if criticality is not None:
            statement = statement.where(Asset.criticality == criticality)

        statement = statement.order_by(Asset.created_at.desc())
        return list(self.db.scalars(statement).all())

    def list_all(self) -> list[Asset]:
        statement = select(Asset).where(
            Asset.is_deleted.is_(False),
            Asset.is_active.is_(True),
            self._visible_asset_filter(),
        ).order_by(Asset.created_at.desc())

        return list(self.db.scalars(statement).all())

    def list_assets_filtered(
        self,
        current_user: Any = None,
        site_id: UUID | None = None,
        equipment_category: str | None = None,
        equipment_category_id: UUID | None = None,
        asset_type_id: UUID | None = None,
        asset_type: str | None = None,
        manufacturer_id: UUID | None = None,
        model_id: UUID | None = None,
        criticality: str | None = None,
        search: str | None = None,
        is_active: bool = True,
        is_deleted: bool = False,
        page: int | None = None,
        page_size: int = 10,
    ) -> tuple[list[Asset], int]:
        statement = (
            select(Asset)
            .outerjoin(Site, Asset.site_id == Site.id)
            .options(
                joinedload(Asset.site),
                joinedload(Asset.dynamic_asset_type),
                joinedload(Asset.site_manufacturer),
                joinedload(Asset.manufacturer_model),
            )
            .where(
                Asset.is_deleted.is_(is_deleted),
                Asset.is_active.is_(is_active),
                self._visible_asset_filter(),
            )
        )

        if current_user is not None:
            from app.core.access import is_data_unrestricted, allowed_client_ids, allowed_site_ids
            if not is_data_unrestricted(self.db, current_user):
                visible_site_ids = set()
                for cid in allowed_client_ids(self.db, current_user):
                    visible_site_ids.update(allowed_site_ids(self.db, current_user, cid))
                if not visible_site_ids: return [], 0
                statement = statement.where(Asset.site_id.in_(visible_site_ids))
        if site_id is not None:
            statement = statement.where(Asset.site_id == site_id)

        if equipment_category and isinstance(equipment_category, str):
            statement = statement.where(
                func.lower(Asset.equipment_category) == equipment_category.strip().lower()
            )
        if equipment_category_id and isinstance(equipment_category_id, UUID):
            statement = statement.where(Asset.equipment_category_id == equipment_category_id)
        if asset_type_id and isinstance(asset_type_id, UUID):
            statement = statement.where(Asset.asset_type_id == asset_type_id)
        if asset_type and isinstance(asset_type, str):
            statement = statement.where(
                func.lower(Asset.asset_type) == asset_type.strip().lower()
            )
        if manufacturer_id and isinstance(manufacturer_id, UUID):
            statement = statement.where(Asset.manufacturer_id == manufacturer_id)
        if model_id and isinstance(model_id, UUID):
            statement = statement.where(Asset.model_id == model_id)
        if criticality and isinstance(criticality, str) and criticality.strip():
            statement = statement.where(func.lower(Asset.criticality) == criticality.strip().lower())
        if search and isinstance(search, str) and search.strip():
            pat = f"%{search.strip()}%"
            statement = statement.where(
                or_(
                    Asset.name.ilike(pat),
                    Asset.code.ilike(pat),
                    Asset.asset_type.ilike(pat),
                    Asset.manufacturer.ilike(pat),
                    Asset.model.ilike(pat),
                )
            )

        statement = statement.order_by(Asset.created_at.desc())

        count_stmt = select(func.count()).select_from(statement.order_by(None).subquery())
        total_count = self.db.scalar(count_stmt) or 0

        if page is not None and page > 0:
            offset = (page - 1) * page_size
            statement = statement.offset(offset).limit(page_size)

        items = list(self.db.scalars(statement).unique().all())
        return items, total_count

    def update(self, asset: Asset) -> Asset:
        asset.updated_at = utc_now()
        self.db.flush()
        return asset

    def soft_delete(self, asset: Asset) -> Asset:
        asset.is_active = False
        asset.is_deleted = True
        asset.deleted_at = utc_now()
        asset.updated_at = utc_now()
        self.db.flush()
        return asset

    
    def get_import_file(self, file_id: UUID) -> FileMaster | None:
        statement = select(FileMaster).where(
            FileMaster.id == file_id,
            FileMaster.parent_type == FileParentType.ASSETS.value,
            FileMaster.purpose == FilePurpose.BULK_IMPORT.value,
            FileMaster.is_deleted.is_(False),
        )
        return self.db.scalar(statement)


    def list_import_files(self) -> list[FileMaster]:
        statement = (
            select(FileMaster)
            .where(
                FileMaster.parent_type == FileParentType.ASSETS.value,
                FileMaster.purpose == FilePurpose.BULK_IMPORT.value,
                FileMaster.is_deleted.is_(False),
            )
            .order_by(FileMaster.created_at.desc())
        )
        return list(self.db.scalars(statement).all())

    
    def list_by_import_file(self, file_id: UUID) -> list[Asset]:
        statement = (
            select(Asset)
            .where(
                Asset.file_id == file_id,
                Asset.is_deleted.is_(False),
            )
            .order_by(Asset.created_at.asc())
        )
        return list(self.db.scalars(statement).all())


    def get_import_counts(self, file_id: UUID) -> dict[str, int]:
        statement = (
            select(Asset.upload_status, func.count(Asset.id))
            .where(
                Asset.file_id == file_id,
                Asset.is_deleted.is_(False),
            )
            .group_by(Asset.upload_status)
        )

        counts = {
            "NEW": 0,
            "INPROGRESS": 0,
            "SUCCESS": 0,
            "ERROR": 0,
        }

        for status, count in self.db.execute(statement):
            if status in counts:
                counts[status] = count

        return counts


    def update_import_status(
        self,
        asset: Asset,
        status: str,
        error: str | None = None,
    ) -> Asset:
        asset.upload_status = status
        asset.error = error
        asset.updated_at = utc_now()
        self.db.flush()
        return asset

from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.modules.assets.models import AssetBulkImportJob


class AssetBulkImportJobRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, job: AssetBulkImportJob) -> AssetBulkImportJob:
        self.db.add(job)
        self.db.flush()
        return job

    def get_by_id(self, file_id: UUID) -> AssetBulkImportJob | None:
        return (
            self.db.query(AssetBulkImportJob)
            .filter(AssetBulkImportJob.id == file_id)
            .first()
        )

    def update_progress(
        self,
        file_id: UUID,
        success_count: int,
        error_count: int,
        processed_rows: int,
        status: str,
        finished_at: datetime | None = None,
    ) -> None:
        job = self.get_by_id(file_id)

        if job is None:
            return

        job.success_count = success_count
        job.error_count = error_count
        job.processed_rows = processed_rows
        job.status = status
        job.updated_at = utc_now()

        if finished_at is not None:
            job.finished_at = finished_at

        self.db.commit()