from uuid import UUID
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.modules.assets_configuration.models import (
    AssetType,
    AssetTypeStandardField,
    AssetTypeFieldMaster,
)


class AssetConfigurationRepository:
    """
    Repository layer for managing Asset Types, Standard Fields, and Field Mappings.
    Direct database access strictly contained within repository queries.
    """

    def __init__(self, db: Session):
        self.db = db

    # ==========================================================================
    # ASSET TYPE OPERATIONS
    # ==========================================================================

    def create_asset_type(self, asset_type: AssetType) -> AssetType:
        self.db.add(asset_type)
        self.db.flush()
        return asset_type

    def get_asset_type_by_id(self, asset_type_id: UUID) -> AssetType | None:
        statement = select(AssetType).where(AssetType.id == asset_type_id)
        return self.db.scalar(statement)

    def get_asset_type_by_dynamic_table(self, dynamic_table_name: str) -> AssetType | None:
        statement = select(AssetType).where(AssetType.dynamic_table_name == dynamic_table_name)
        return self.db.scalar(statement)

    def get_asset_type_by_key(self, type_key: str) -> AssetType | None:
        statement = select(AssetType).where(AssetType.type_key == type_key.strip().upper())
        return self.db.scalar(statement)

    def get_asset_type_by_name_or_key(self, name_or_key: str) -> AssetType | None:
        trimmed = name_or_key.strip()
        statement = select(AssetType).where(
            or_(
                func.upper(AssetType.type_key) == trimmed.upper(),
                func.lower(AssetType.type_name) == trimmed.lower(),
            )
        )
        return self.db.scalar(statement)

    def list_asset_types(
        self,
        is_active: bool | None = None,
        equipment_category: str | None = None,
        equipment_category_id: UUID | None = None,
    ) -> list[AssetType]:
        statement = select(AssetType)
        if is_active is not None:
            statement = statement.where(AssetType.is_active == is_active)
        if equipment_category and equipment_category.strip():
            statement = statement.where(
                func.lower(AssetType.equipment_category) == equipment_category.strip().lower()
            )
        if equipment_category_id is not None:
            statement = statement.where(AssetType.equipment_category_id == equipment_category_id)
        statement = statement.order_by(AssetType.type_name.asc())
        return list(self.db.scalars(statement).all())

    
    def list_asset_types_paginated(
        self,
        is_active: bool | None = None,
        equipment_category: str | None = None,
        equipment_category_id: UUID | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[AssetType], int]:
        """
        Retrieve asset types with pagination and optional filters.

        Returns:
            A tuple containing:
            - Paginated list of AssetType records
            - Total number of matching records
        """

        # Build the base query.
        statement = select(AssetType)

        # Apply filters.
        if is_active is not None:
            statement = statement.where(
                AssetType.is_active == is_active
            )

        if equipment_category and equipment_category.strip():
            statement = statement.where(
                func.lower(AssetType.equipment_category)
                == equipment_category.strip().lower()
            )

        if equipment_category_id is not None:
            statement = statement.where(
                AssetType.equipment_category_id == equipment_category_id
            )

        # Count all matching records before pagination.
        count_statement = (
            select(func.count())
            .select_from(AssetType)
            .where(*statement._where_criteria)
        )

        total = self.db.scalar(count_statement) or 0

        # Apply ordering and pagination.
        paginated_statement = (
            statement
            .order_by(AssetType.type_name.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        items = list(self.db.scalars(paginated_statement).all())

        return items, total


    def update_asset_type(self, asset_type: AssetType) -> AssetType:
        self.db.add(asset_type)
        self.db.flush()
        return asset_type

    def set_asset_type_status(
        self, asset_type: AssetType, is_active: bool
    ) -> AssetType:
        asset_type.is_active = is_active
        self.db.add(asset_type)
        self.db.flush()
        return asset_type

    def delete_asset_type(self, asset_type: AssetType) -> None:
        self.db.delete(asset_type)
        self.db.flush()

    def count_assets_by_asset_type(
        self, asset_type_id: UUID, type_key: str | None = None
    ) -> int:
        from app.modules.assets.models import Asset

        filters = [Asset.asset_type_id == asset_type_id]
        if type_key:
            filters.append(func.upper(Asset.asset_type) == type_key.strip().upper())
        statement = select(func.count(Asset.id)).where(or_(*filters))
        return self.db.scalar(statement) or 0


    # ==========================================================================
    # STANDARD FIELD OPERATIONS
    # ==========================================================================

    def create_standard_field(
        self, standard_field: AssetTypeStandardField
    ) -> AssetTypeStandardField:
        self.db.add(standard_field)
        self.db.flush()
        return standard_field

    def get_standard_field_by_id(
        self, field_id: UUID
    ) -> AssetTypeStandardField | None:
        statement = select(AssetTypeStandardField).where(
            AssetTypeStandardField.id == field_id
        )
        return self.db.scalar(statement)

    def get_standard_field_by_key(
        self, field_key: str
    ) -> AssetTypeStandardField | None:
        statement = select(AssetTypeStandardField).where(
            AssetTypeStandardField.field_key == field_key.strip().lower()
        )
        return self.db.scalar(statement)

    def list_standard_fields(
        self, is_active: bool | None = None
    ) -> list[AssetTypeStandardField]:
        statement = select(AssetTypeStandardField)
        if is_active is not None:
            statement = statement.where(AssetTypeStandardField.is_active == is_active)
        statement = statement.order_by(AssetTypeStandardField.field_label.asc())
        return list(self.db.scalars(statement).all())

    def update_standard_field(
        self, standard_field: AssetTypeStandardField
    ) -> AssetTypeStandardField:
        self.db.add(standard_field)
        self.db.flush()
        return standard_field

    def set_standard_field_status(
        self, standard_field: AssetTypeStandardField, is_active: bool
    ) -> AssetTypeStandardField:
        standard_field.is_active = is_active
        self.db.add(standard_field)
        self.db.flush()
        return standard_field

    def delete_standard_field(
        self, standard_field: AssetTypeStandardField
    ) -> None:
        self.db.delete(standard_field)
        self.db.flush()


    # ==========================================================================
    # FIELD MASTER (MAPPINGS) OPERATIONS
    # ==========================================================================

    def create_field_mapping(
        self, mapping: AssetTypeFieldMaster
    ) -> AssetTypeFieldMaster:
        self.db.add(mapping)
        self.db.flush()
        return mapping

    def get_field_mapping_by_id(
        self, asset_type_id: UUID, field_id: UUID
    ) -> AssetTypeFieldMaster | None:
        statement = select(AssetTypeFieldMaster).where(
            AssetTypeFieldMaster.asset_type_id == asset_type_id,
            AssetTypeFieldMaster.id == field_id,
        )
        return self.db.scalar(statement)

    def get_field_mapping_by_id_only(
        self, field_id: UUID
    ) -> AssetTypeFieldMaster | None:
        statement = select(AssetTypeFieldMaster).where(
            AssetTypeFieldMaster.id == field_id
        )
        return self.db.scalar(statement)

    def delete_field_mapping(
        self, mapping: AssetTypeFieldMaster
    ) -> None:
        self.db.delete(mapping)
        self.db.flush()

    def get_field_mapping_by_key(
        self, asset_type_id: UUID, field_key: str
    ) -> AssetTypeFieldMaster | None:
        statement = select(AssetTypeFieldMaster).where(
            AssetTypeFieldMaster.asset_type_id == asset_type_id,
            AssetTypeFieldMaster.field_key == field_key.strip().lower(),
        )
        return self.db.scalar(statement)

    def list_field_mappings(
        self, asset_type_id: UUID, is_active: bool | None = None
    ) -> list[AssetTypeFieldMaster]:
        statement = select(AssetTypeFieldMaster).where(
            AssetTypeFieldMaster.asset_type_id == asset_type_id
        )
        if is_active is not None:
            statement = statement.where(AssetTypeFieldMaster.is_active == is_active)
        statement = statement.order_by(
            AssetTypeFieldMaster.display_order.asc(),
            AssetTypeFieldMaster.created_at.asc(),
        )
        return list(self.db.scalars(statement).all())

    def get_active_fields_for_asset_type(
        self, asset_type_id: UUID
    ) -> list[AssetTypeFieldMaster]:
        statement = (
            select(AssetTypeFieldMaster)
            .where(
                AssetTypeFieldMaster.asset_type_id == asset_type_id,
                AssetTypeFieldMaster.is_active.is_(True),
            )
            .order_by(
                AssetTypeFieldMaster.display_order.asc(),
                AssetTypeFieldMaster.created_at.asc(),
            )
        )
        return list(self.db.scalars(statement).all())

    def update_field_mapping(
        self, mapping: AssetTypeFieldMaster
    ) -> AssetTypeFieldMaster:
        self.db.add(mapping)
        self.db.flush()
        return mapping

    def set_field_mapping_status(
        self, mapping: AssetTypeFieldMaster, is_active: bool
    ) -> AssetTypeFieldMaster:
        mapping.is_active = is_active
        self.db.add(mapping)
        self.db.flush()
        return mapping


    def list_mappings_for_standard_field(
        self, standard_field_id: UUID
    ) -> list[AssetTypeFieldMaster]:
        statement = (
            select(AssetTypeFieldMaster)
            .where(AssetTypeFieldMaster.standard_field_id == standard_field_id)
            .order_by(
                AssetTypeFieldMaster.display_order.asc(),
                AssetTypeFieldMaster.created_at.asc(),
            )
        )
        return list(self.db.scalars(statement).all())

    def get_field_mapping_by_standard_field(
        self, asset_type_id: UUID, standard_field_id: UUID
    ) -> AssetTypeFieldMaster | None:
        statement = select(AssetTypeFieldMaster).where(
            AssetTypeFieldMaster.asset_type_id == asset_type_id,
            AssetTypeFieldMaster.standard_field_id == standard_field_id,
        )
        return self.db.scalar(statement)
