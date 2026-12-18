from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import mysql, sqlite
from sqlalchemy.schema import CreateTable

from app.core.exceptions import AppException
from app.modules.assets_configuration import dynamic_tables
from app.modules.assets_configuration.dynamic_tables import (
    add_column_to_dynamic_table,
    create_dynamic_asset_table,
    drop_column_from_dynamic_table,
    get_dynamic_asset_record,
    get_dynamic_asset_records_batch,
    get_table_existing_columns,
    insert_dynamic_asset_record,
    validate_dynamic_table_name,
    validate_identifier,
)


@pytest.fixture
def dynamic_db():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        for parent_table in ("assets", "sites", "asset_type"):
            connection.exec_driver_sql(
                f"CREATE TABLE {parent_table} (id BLOB PRIMARY KEY)"
            )
    try:
        with engine.begin() as connection:
            yield connection
    finally:
        engine.dispose()


def test_identifier_validation_rejects_suffixes_and_non_asset_tables():
    for identifier in ("valid_name\n", "valid_name ", "valid_name;DROP", "x" * 65):
        with pytest.raises(AppException):
            validate_identifier(identifier, "table name")

    for table_name in ("sites", "asset_", "asset_dynamic;DROP"):
        with pytest.raises(AppException):
            validate_dynamic_table_name(table_name)

    assert validate_dynamic_table_name("asset_transformer_01234567") == (
        "asset_transformer_01234567"
    )


def test_dynamic_table_and_indexes_are_created_idempotently(dynamic_db):
    table_name = "asset_transformer_01234567"

    create_dynamic_asset_table(dynamic_db, table_name)
    create_dynamic_asset_table(dynamic_db, table_name)

    assert {
        "id",
        "asset_id",
        "asset_code",
        "site_id",
        "asset_type_id",
        "additional_fields",
        "created_at",
        "updated_at",
    }.issubset(get_table_existing_columns(dynamic_db, table_name))
    assert "idx_asset_transformer_01234567_sc" in {
        index["name"] for index in inspect(dynamic_db).get_indexes(table_name)
    }


def test_dynamic_table_schema_compiles_for_mysql_and_sqlite():
    table_name = "asset_select_01234567"
    mysql_table = dynamic_tables._build_dynamic_asset_table(table_name, "mysql")
    sqlite_table = dynamic_tables._build_dynamic_asset_table(table_name, "sqlite")

    mysql_ddl = str(CreateTable(mysql_table).compile(dialect=mysql.dialect()))
    sqlite_ddl = str(CreateTable(sqlite_table).compile(dialect=sqlite.dialect()))

    assert "`asset_select_01234567`" in mysql_ddl
    assert "BINARY(16)" in mysql_ddl
    assert "ENGINE=InnoDB" in mysql_ddl
    assert '"asset_select_01234567"' in sqlite_ddl
    assert "BINARY(16)" in sqlite_ddl
    assert "FOREIGN KEY" in sqlite_ddl


def test_dynamic_column_operations_quote_identifiers_and_protect_system_columns(
    dynamic_db,
):
    table_name = "asset_transformer_01234567"
    create_dynamic_asset_table(dynamic_db, table_name)

    assert add_column_to_dynamic_table(
        dynamic_db, table_name, "owner; DROP TABLE sites;--", "string"
    )
    assert "owner_drop_table_sites" in get_table_existing_columns(
        dynamic_db, table_name
    )
    assert not add_column_to_dynamic_table(
        dynamic_db, table_name, "owner; DROP TABLE sites;--", "string"
    )
    assert inspect(dynamic_db).has_table("sites")
    assert not drop_column_from_dynamic_table(dynamic_db, table_name, "asset_id")
    assert drop_column_from_dynamic_table(
        dynamic_db, table_name, "owner; DROP TABLE sites;--"
    )
    assert not drop_column_from_dynamic_table(
        dynamic_db, table_name, "missing_field"
    )


def test_dynamic_column_drop_propagates_database_failures(monkeypatch):
    engine = create_engine("sqlite://")

    class FailedConnection:
        dialect = engine.dialect

        def execute(self, _statement):
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(dynamic_tables, "_resolve_connection", lambda _bind: FailedConnection())
    monkeypatch.setattr(
        dynamic_tables,
        "get_table_existing_columns",
        lambda _bind, _table: {"custom_field"},
    )

    with pytest.raises(RuntimeError, match="database unavailable"):
        drop_column_from_dynamic_table(object(), "asset_test_12345678", "custom_field")

    engine.dispose()


def test_single_and_batch_asset_reads_bind_asset_ids(dynamic_db):
    table_name = "asset_transformer_01234567"
    asset_id = uuid4()
    site_id = uuid4()
    asset_type_id = uuid4()
    create_dynamic_asset_table(dynamic_db, table_name)
    insert_dynamic_asset_record(
        dynamic_db,
        table_name,
        {
            "asset_id": asset_id,
            "asset_code": "ASSET-1",
            "site_id": site_id,
            "asset_type_id": asset_type_id,
            "notes": "Synthetic test record",
        },
        [("notes", "string")],
    )

    single = get_dynamic_asset_record(dynamic_db, table_name, asset_id)
    assert single is not None
    assert single["asset_id"] == asset_id
    assert single["asset_code"] == "ASSET-1"
    assert single["notes"] == "Synthetic test record"
    assert get_dynamic_asset_record(dynamic_db, table_name, uuid4()) is None

    batch = get_dynamic_asset_records_batch(
        dynamic_db, table_name, [asset_id, uuid4()]
    )
    assert list(batch) == [asset_id]
    assert batch[asset_id]["notes"] == "Synthetic test record"
    assert get_dynamic_asset_records_batch(dynamic_db, table_name, ["not-a-uuid"]) == {}
