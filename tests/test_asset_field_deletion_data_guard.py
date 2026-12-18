from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from unittest.mock import Mock

from app.core.exceptions import AppException
from app.modules.assets_configuration.dynamic_tables import (
    add_column_to_dynamic_table,
    create_dynamic_asset_table,
    insert_dynamic_asset_record,
)
from app.modules.assets_configuration.models import AssetType
from app.modules.assets_configuration.repository import AssetConfigurationRepository
from app.modules.assets_configuration.service import AssetConfigurationService
from app.modules.users.models import User


@pytest.mark.parametrize(
    ("field_value", "should_block"),
    [("existing data", True), ("", False)],
)
def test_field_deletion_data_guard_uses_core_query_and_preserves_data(
    field_value, should_block, monkeypatch
):
    engine = create_engine("sqlite://")
    asset_type_id = uuid4()
    field_id = uuid4()
    table_name = "asset_field_guard_01234567"
    asset_type = AssetType(
        id=asset_type_id,
        type_key="FIELD_GUARD",
        type_name="Field Guard",
        dynamic_table_name=table_name,
        field_schema=[
            {
                "id": str(field_id),
                "field_key": "inspection_note",
                "field_label": "Inspection note",
            }
        ],
    )

    try:
        with engine.begin() as connection:
            for parent_table in ("assets", "sites", "asset_type"):
                connection.exec_driver_sql(
                    f"CREATE TABLE {parent_table} (id BLOB PRIMARY KEY)"
                )
            create_dynamic_asset_table(connection, table_name)
            add_column_to_dynamic_table(
                connection, table_name, "inspection_note", "string"
            )
            if field_value:
                insert_dynamic_asset_record(
                    connection,
                    table_name,
                    {
                        "asset_id": uuid4(),
                        "asset_code": "ASSET-1",
                        "site_id": uuid4(),
                        "asset_type_id": asset_type_id,
                        "inspection_note": field_value,
                    },
                    [("inspection_note", "string")],
                )

        with Session(engine) as db:
            service = AssetConfigurationService(db)
            repository = Mock(spec=AssetConfigurationRepository)
            repository.get_asset_type_by_id.return_value = asset_type
            repository.get_field_mapping_by_id_only.return_value = None
            monkeypatch.setattr(service, "repository", repository)
            current_user = User(id=uuid4())

            if should_block:
                with pytest.raises(AppException, match="existing assets contain data"):
                    service.delete_field_mapping(
                        asset_type_id, field_id, current_user=current_user
                    )
                repository.update_asset_type.assert_not_called()
                assert asset_type.field_schema is not None
                assert asset_type.field_schema[0]["field_key"] == "inspection_note"
            else:
                response = service.delete_field_mapping(
                    asset_type_id, field_id, current_user=current_user
                )
                assert response.success
                assert asset_type.field_schema == []
                repository.update_asset_type.assert_called_once_with(asset_type)
    finally:
        engine.dispose()
