from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.modules.assets.models import Asset
from app.modules.files.models import FileMaster
from app.modules.site_layouts.models import SiteLayout, SiteLayoutAssetPin


class SiteLayoutRepository:
    def __init__(self, db: Session):
        self.db = db

    def create_layout(self, layout: SiteLayout) -> SiteLayout:
        self.db.add(layout)
        self.db.flush()
        return layout

    def get_layout(self, layout_id: UUID, site_id: UUID | None = None) -> SiteLayout | None:
        statement = select(SiteLayout).where(
            SiteLayout.id == layout_id,
            SiteLayout.is_deleted.is_(False),
        )
        if site_id is not None:
            statement = statement.where(SiteLayout.site_id == site_id)
        return self.db.scalar(statement)

    def list_layouts(self, site_id: UUID) -> list[SiteLayout]:
        statement = (
            select(SiteLayout)
            .where(
                SiteLayout.site_id == site_id,
                SiteLayout.is_deleted.is_(False),
            )
            .order_by(SiteLayout.created_at.desc())
        )
        return list(self.db.scalars(statement).all())

    def update_layout(self, layout: SiteLayout) -> SiteLayout:
        layout.updated_at = utc_now()
        self.db.flush()
        return layout

    def get_file(self, file_id: UUID) -> FileMaster | None:
        return self.db.scalar(
            select(FileMaster).where(
                FileMaster.id == file_id,
                FileMaster.is_deleted.is_(False),
            )
        )

    def create_pin(self, pin: SiteLayoutAssetPin) -> SiteLayoutAssetPin:
        self.db.add(pin)
        self.db.flush()
        return pin

    def get_pin(self, pin_id: UUID, layout_id: UUID) -> SiteLayoutAssetPin | None:
        return self.db.scalar(
            select(SiteLayoutAssetPin).where(
                SiteLayoutAssetPin.id == pin_id,
                SiteLayoutAssetPin.layout_id == layout_id,
                SiteLayoutAssetPin.is_deleted.is_(False),
            )
        )

    def get_active_pin_for_asset(
        self, layout_id: UUID, asset_id: UUID
    ) -> SiteLayoutAssetPin | None:
        return self.db.scalar(
            select(SiteLayoutAssetPin).where(
                SiteLayoutAssetPin.layout_id == layout_id,
                SiteLayoutAssetPin.asset_id == asset_id,
                SiteLayoutAssetPin.is_deleted.is_(False),
            )
        )

    def list_pins(self, layout_id: UUID) -> list[tuple[SiteLayoutAssetPin, Asset]]:
        statement = (
            select(SiteLayoutAssetPin, Asset)
            .join(Asset, Asset.id == SiteLayoutAssetPin.asset_id)
            .where(
                SiteLayoutAssetPin.layout_id == layout_id,
                SiteLayoutAssetPin.is_deleted.is_(False),
                Asset.is_deleted.is_(False),
            )
            .order_by(SiteLayoutAssetPin.created_at.asc())
        )
        return list(self.db.execute(statement).all())


    def list_active_pins_for_layout(self, layout_id: UUID) -> list[SiteLayoutAssetPin]:
        statement = select(SiteLayoutAssetPin).where(
            SiteLayoutAssetPin.layout_id == layout_id,
            SiteLayoutAssetPin.is_deleted.is_(False),
        )
        return list(self.db.scalars(statement).all())

    def update_pin(self, pin: SiteLayoutAssetPin) -> SiteLayoutAssetPin:
        pin.updated_at = utc_now()
        self.db.flush()
        return pin

    def get_asset(self, asset_id: UUID) -> Asset | None:
        return self.db.scalar(
            select(Asset).where(
                Asset.id == asset_id,
                Asset.is_deleted.is_(False),
            )
        )
