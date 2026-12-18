"""
Dynamic Physical Asset Tables Manager
Handles:
1. Dynamic physical table name generation (sanitized, unique, <= 64 chars).
2. Physical DDL creation of per-Asset-Type MySQL/SQLite tables.
3. Adding standard field columns to physical tables dynamically.
4. CRUD operations for detail records in physical dynamic tables.
"""
import re
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    JSON,
    MetaData,
    Numeric,
    String,
    Table,
    UniqueConstraint,
    DDL,
    bindparam,
    inspect,
    select,
    or_,
)
from sqlalchemy import ForeignKeyConstraint
from sqlalchemy.sql import quoted_name
from sqlalchemy.types import TypeEngine

from app.common.types import UUIDBinary
from app.common.utils import generate_uuid, utc_now
from app.core.exceptions import AppException

# System-managed columns that exist on every dynamic asset table
SYSTEM_DYNAMIC_COLUMNS: set[str] = {
    "id",
    "asset_id",
    "asset_code",
    "site_id",
    "asset_type_id",
    "additional_fields",
    "created_at",
    "updated_at",
}


def sanitize_identifier(name: str) -> str:
    """Sanitizes an arbitrary string into a safe SQL identifier."""
    clean = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()
    return clean or "field"


def validate_identifier(name: str, identifier_type: str = "identifier") -> str:
    """Validates that a table or column name contains only allowed characters."""
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", name):
        raise AppException(
            f"Invalid {identifier_type} '{name}'. Must be 1-64 alphanumeric characters or underscores.",
            status_code=400,
        )
    return name


def validate_dynamic_table_name(name: str) -> str:
    """Restrict physical table operations to generated asset tables."""
    validate_identifier(name, "table name")
    if not name.startswith("asset_") or len(name) == len("asset_"):
        raise AppException(
            "Dynamic table names must use the generated asset_ prefix.",
            status_code=400,
        )
    return name


def generate_dynamic_table_name(type_name: str, type_key: str | None = None) -> str:
    """
    Generates a unique, sanitized physical MySQL table name (max 64 chars).
    Format: asset_{sanitized_name}_{8_char_hex}
    Example: asset_power_transformer_a81f92c3
    """
    base = type_name.strip() if type_name else (type_key or "asset")
    sanitized = sanitize_identifier(base)
    # Prefix: 'asset_' (6 chars), Suffix: '_xxxxxxxx' (9 chars)
    # 64 - 15 = 49 max length for sanitized base
    truncated = sanitized[:49].rstrip("_")
    suffix = uuid4().hex[:8]
    table_name = f"asset_{truncated}_{suffix}"
    return validate_identifier(table_name, "table name")


def get_sql_column_type(field_type: str) -> str:
    """Returns MySQL DDL column type definition."""
    ft = (field_type or "string").strip().lower()
    if ft in {"string", "text", "select"}:
        return "VARCHAR(255)"
    elif ft == "integer":
        return "INT"
    elif ft == "number":
        return "DECIMAL(14, 4)"
    elif ft == "boolean":
        return "BOOLEAN"
    elif ft == "date":
        return "DATE"
    elif ft == "multiselect":
        return "JSON"
    else:
        return "VARCHAR(255)"


def get_sa_column_type(field_type: str) -> TypeEngine[Any]:
    """Returns SQLAlchemy Column type object."""
    ft = (field_type or "string").strip().lower()
    if ft in {"string", "text", "select"}:
        return String(255)
    elif ft == "integer":
        return Integer()
    elif ft == "number":
        return Numeric(14, 4)
    elif ft == "boolean":
        return Boolean()
    elif ft == "date":
        return Date()
    elif ft == "multiselect":
        return JSON()
    else:
        return String(255)


def _resolve_connection(bind_or_conn):
    """Extracts a Connection if a Session is provided."""
    if hasattr(bind_or_conn, "connection") and callable(getattr(bind_or_conn, "connection")):
        return bind_or_conn.connection()
    return bind_or_conn


def _reflect_dynamic_asset_table(conn, table_name: str) -> Table:
    table = Table(
        quoted_name(table_name, True),
        MetaData(),
        autoload_with=conn,
        resolve_fks=False,
    )
    for column_name in ("id", "asset_id", "site_id", "asset_type_id"):
        if column_name in table.c:
            table.c[column_name].type = UUIDBinary()
    return table


def _build_dynamic_asset_table(table_name: str, dialect_name: str) -> Table:
    validate_dynamic_table_name(table_name)
    metadata = MetaData()
    for parent_table in ("assets", "sites", "asset_type"):
        Table(parent_table, metadata, Column("id", UUIDBinary(), primary_key=True))

    table = Table(
        quoted_name(table_name, True),
        metadata,
        Column("id", UUIDBinary(), nullable=False, primary_key=True),
        Column("asset_id", UUIDBinary(), nullable=False),
        Column("asset_code", String(100), nullable=False),
        Column("site_id", UUIDBinary(), nullable=False),
        Column("asset_type_id", UUIDBinary(), nullable=False),
        Column("additional_fields", JSON, nullable=True),
        Column("created_at", DateTime, nullable=False),
        Column("updated_at", DateTime, nullable=False),
        UniqueConstraint("asset_id", name=f"uq_{table_name[:40]}_aid"),
        ForeignKeyConstraint(
            ["asset_id"], ["assets.id"],
            name=f"fk_{table_name[:35]}_aid",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["site_id"], ["sites.id"],
            name=f"fk_{table_name[:35]}_sid",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["asset_type_id"], ["asset_type.id"],
            name=f"fk_{table_name[:35]}_atid",
            ondelete="CASCADE",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    Index(f"idx_{table_name[:40]}_sc", table.c.site_id, table.c.asset_code)
    if dialect_name != "sqlite":
        Index(f"idx_{table_name[:40]}_atid", table.c.asset_type_id)
    return table


def create_dynamic_asset_table(bind_or_conn, table_name: str) -> None:
    """
    Creates a physical dynamic table for an Asset Type if it does not exist.
    Contains system-managed columns: id, asset_id, asset_code, site_id, asset_type_id,
    additional_fields, created_at, updated_at.
    """
    validate_dynamic_table_name(table_name)
    conn = _resolve_connection(bind_or_conn)
    table = _build_dynamic_asset_table(table_name, conn.dialect.name)
    table.create(conn, checkfirst=True)


def get_table_existing_columns(bind_or_conn, table_name: str) -> set[str]:
    """Returns the set of column names currently present in the dynamic table."""
    validate_dynamic_table_name(table_name)
    conn = _resolve_connection(bind_or_conn)
    inspector = inspect(conn)
    if not inspector.has_table(table_name):
        return set()
    cols = inspector.get_columns(table_name)
    return {c["name"] for c in cols}


def add_column_to_dynamic_table(
    bind_or_conn,
    table_name: str,
    field_key: str,
    field_type: str,
) -> bool:
    """
    Adds a standard field column to the physical dynamic table if it does not already exist.
    Returns True if a new column was created, False if it already existed.
    """
    validate_dynamic_table_name(table_name)
    clean_field_key = sanitize_identifier(field_key)
    validate_identifier(clean_field_key, "column name")
    conn = _resolve_connection(bind_or_conn)

    existing_cols = get_table_existing_columns(conn, table_name)
    if clean_field_key in existing_cols:
        return False

    col_sql_type = get_sql_column_type(field_type)
    quote = conn.dialect.identifier_preparer.quote
    ddl_statement = DDL(
        f"ALTER TABLE {quote(table_name)} "
        f"ADD COLUMN {quote(clean_field_key)} {col_sql_type} NULL"
    )
    conn.execute(ddl_statement)
    return True


def drop_column_from_dynamic_table(
    bind_or_conn,
    table_name: str,
    field_key: str,
) -> bool:
    """
    Safely drops a non-system column from the physical dynamic table if it exists.
    Returns True if dropped, False if not found or if protected system column.
    """
    validate_dynamic_table_name(table_name)
    clean_field_key = sanitize_identifier(field_key)
    validate_identifier(clean_field_key, "column name")
    if clean_field_key in SYSTEM_DYNAMIC_COLUMNS:
        return False

    conn = _resolve_connection(bind_or_conn)
    existing_cols = get_table_existing_columns(conn, table_name)
    if clean_field_key not in existing_cols:
        return False

    quote = conn.dialect.identifier_preparer.quote
    ddl_statement = DDL(
        f"ALTER TABLE {quote(table_name)} DROP COLUMN {quote(clean_field_key)}"
    )
    conn.execute(ddl_statement)
    return True


def build_dynamic_table_schema(table_name: str, column_defs: list[tuple[str, str]] | None = None) -> Table:
    """
    Constructs a SQLAlchemy Table object matching the current dynamic table definition.
    Used for safe, parameterized insert and select statements.
    """
    validate_dynamic_table_name(table_name)
    metadata = MetaData()
    columns = [
        Column("id", UUIDBinary(), primary_key=True, default=generate_uuid),
        Column("asset_id", UUIDBinary(), nullable=False, unique=True, index=True),
        Column("asset_code", String(100), nullable=False, index=True),
        Column("site_id", UUIDBinary(), nullable=False, index=True),
        Column("asset_type_id", UUIDBinary(), nullable=False, index=True),
        Column("additional_fields", JSON, nullable=True),
        Column("created_at", DateTime, nullable=False, default=utc_now),
        Column("updated_at", DateTime, nullable=False, default=utc_now, onupdate=utc_now),
    ]

    if column_defs:
        for f_key, f_type in column_defs:
            if f_key not in SYSTEM_DYNAMIC_COLUMNS:
                clean_field_key = validate_identifier(f_key, "column name")
                col_type = get_sa_column_type(f_type)
                columns.append(
                    Column(quoted_name(clean_field_key, True), col_type, nullable=True)
                )

    return Table(quoted_name(table_name, True), metadata, *columns)


def insert_dynamic_asset_record(
    bind_or_conn,
    table_name: str,
    row_data: dict[str, Any],
    column_defs: list[tuple[str, str]] | None = None,
) -> None:
    """Inserts a new asset detail record into the Asset Type's physical dynamic table."""
    validate_dynamic_table_name(table_name)
    conn = _resolve_connection(bind_or_conn)
    existing_cols = get_table_existing_columns(conn, table_name)
    if not existing_cols:
        create_dynamic_asset_table(conn, table_name)
        existing_cols = get_table_existing_columns(conn, table_name)

    # Ensure any field in row_data has a physical column
    if column_defs:
        for f_key, f_type in column_defs:
            if f_key not in existing_cols and f_key in row_data:
                add_column_to_dynamic_table(conn, table_name, f_key, f_type)
                existing_cols.add(f_key)

    clean_row = {k: v for k, v in row_data.items() if k in existing_cols}
    for uuid_col in ("id", "asset_id", "site_id", "asset_type_id"):
        if uuid_col in clean_row:
            u_val = clean_row[uuid_col]
            if isinstance(u_val, (bytes, bytearray)) and len(u_val) == 16:
                clean_row[uuid_col] = UUID(bytes=bytes(u_val))
            elif isinstance(u_val, str):
                clean_row[uuid_col] = UUID(u_val)

    if "id" not in clean_row or not clean_row["id"]:
        clean_row["id"] = generate_uuid()
    if "created_at" not in clean_row or not clean_row["created_at"]:
        clean_row["created_at"] = utc_now()
    if "updated_at" not in clean_row or not clean_row["updated_at"]:
        clean_row["updated_at"] = utc_now()

    # Build schema and execute parameterized insert
    used_defs = column_defs or [(k, "string") for k in clean_row if k not in SYSTEM_DYNAMIC_COLUMNS]
    table = build_dynamic_table_schema(table_name, used_defs)
    from sqlalchemy import insert
    stmt = insert(table).values(**clean_row)
    conn.execute(stmt)


def get_dynamic_asset_record(
    bind_or_conn,
    table_name: str,
    asset_id: UUID,
) -> dict[str, Any] | None:
    """Retrieves the dynamic detail record by asset_id with all physical columns."""
    validate_dynamic_table_name(table_name)

    conn = _resolve_connection(bind_or_conn)

    # Return None only when the dynamic table genuinely does not exist.
    inspector = inspect(conn)
    if not inspector.has_table(table_name):
        return None

    # Normalize asset ID
    target_aid = asset_id

    if isinstance(target_aid, (bytes, bytearray)) and len(target_aid) == 16:
        target_aid = UUID(bytes=bytes(target_aid))
    elif isinstance(target_aid, str):
        target_aid = UUID(target_aid)

    target_aid_bytes = target_aid.bytes
    target_aid_str = str(target_aid)

    # Execute parameterized query.
    # Database errors are allowed to propagate to the caller.
    table = _reflect_dynamic_asset_table(conn, table_name)
    stmt = select(table).where(
        or_(
            table.c.asset_id == bindparam("aid_bin"),
            table.c.asset_id == bindparam("aid_str"),
        )
    )

    row = conn.execute(
        stmt,
        {
            "aid_bin": target_aid_bytes,
            "aid_str": target_aid_str,
        },
    ).mappings().first()

    if row is None:
        return None

    result = dict(row)

    # Convert UUID columns from bytes or strings into UUID objects.
    for key in ("id", "asset_id", "site_id", "asset_type_id"):
        value = result.get(key)

        if isinstance(value, (bytes, bytearray)) and len(value) == 16:
            result[key] = UUID(bytes=bytes(value))

        elif isinstance(value, str):
            try:
                result[key] = UUID(value)
            except ValueError:
                pass

    # Deserialize additional_fields if stored as a JSON string.
    val_af = result.get("additional_fields")

    if isinstance(val_af, str):
        try:
            import json
            result["additional_fields"] = json.loads(val_af)
        except (ValueError, TypeError):
            pass

    return result


def get_dynamic_asset_records_batch(
    bind_or_conn,
    table_name: str,
    asset_ids: list[UUID],
) -> dict[UUID, dict[str, Any]]:
    """Retrieves dynamic detail records for multiple asset_ids in a single batch query."""
    if not asset_ids:
        return {}
    validate_dynamic_table_name(table_name)
    conn = _resolve_connection(bind_or_conn)
    inspector = inspect(conn)
    if not inspector.has_table(table_name):
        return {}

    target_aids = []
    for aid in asset_ids:
        if isinstance(aid, (bytes, bytearray)) and len(aid) == 16:
            target_aids.append(UUID(bytes=bytes(aid)))
        elif isinstance(aid, str):
            try:
                target_aids.append(UUID(aid))
            except ValueError:
                pass
        elif isinstance(aid, UUID):
            target_aids.append(aid)

    if not target_aids:
        return {}

    bin_ids = [aid.bytes for aid in target_aids]
    str_ids = [str(aid) for aid in target_aids]

    table = _reflect_dynamic_asset_table(conn, table_name)
    stmt = select(table).where(
        or_(
            table.c.asset_id.in_(bin_ids),
            table.c.asset_id.in_(str_ids),
        )
    )
    rows = conn.execute(stmt).mappings().all()
    results: dict[UUID, dict[str, Any]] = {}
    for row in rows:
        rec = dict(row)
        for key in ("id", "asset_id", "site_id", "asset_type_id"):
            val = rec.get(key)
            if isinstance(val, (bytes, bytearray)) and len(val) == 16:
                rec[key] = UUID(bytes=bytes(val))
            elif isinstance(val, str):
                try:
                    rec[key] = UUID(val)
                except ValueError:
                    pass

        val_af = rec.get("additional_fields")
        if isinstance(val_af, str):
            try:
                import json
                rec["additional_fields"] = json.loads(val_af)
            except (ValueError, TypeError):
                pass

        aid = rec.get("asset_id")
        if aid and isinstance(aid, UUID):
            results[aid] = rec

    return results


def update_dynamic_asset_record(
    bind_or_conn,
    table_name: str,
    asset_id: UUID,
    update_data: dict[str, Any],
    column_defs: list[tuple[str, str]] | None = None,
) -> None:
    """Updates an existing dynamic detail record by asset_id."""
    validate_dynamic_table_name(table_name)
    conn = _resolve_connection(bind_or_conn)
    existing_cols = get_table_existing_columns(conn, table_name)
    if not existing_cols:
        return

    # Add any missing column if provided in update
    if column_defs:
        for f_key, f_type in column_defs:
            if f_key not in existing_cols and f_key in update_data:
                add_column_to_dynamic_table(conn, table_name, f_key, f_type)
                existing_cols.add(f_key)

    clean_update = {k: v for k, v in update_data.items() if k in existing_cols and k not in {"id", "asset_id"}}
    clean_update["updated_at"] = utc_now()

    used_defs = column_defs or [(k, "string") for k in clean_update if k not in SYSTEM_DYNAMIC_COLUMNS]
    table = build_dynamic_table_schema(table_name, used_defs)
    from sqlalchemy import update
    target_aid = asset_id
    if isinstance(target_aid, (bytes, bytearray)) and len(target_aid) == 16:
        target_aid = UUID(bytes=bytes(target_aid))
    elif isinstance(target_aid, str):
        target_aid = UUID(target_aid)

    stmt = update(table).where(table.c.asset_id == target_aid).values(**clean_update)
    conn.execute(stmt)
