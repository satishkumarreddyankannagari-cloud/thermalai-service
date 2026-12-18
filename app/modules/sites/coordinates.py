"""Add optional site coordinates to databases created before DASH-04."""

from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError


def ensure_site_coordinates(engine: Engine) -> None:
    migrations = (
        ("latitude", "ALTER TABLE sites ADD COLUMN latitude FLOAT NULL"),
        ("longitude", "ALTER TABLE sites ADD COLUMN longitude FLOAT NULL"),
    )
    for name, statement in migrations:
        if name in {column["name"] for column in inspect(engine).get_columns("sites")}:
            continue
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(statement)
        except DBAPIError:
            # Another application worker may have added the same column.
            if name not in {column["name"] for column in inspect(engine).get_columns("sites")}:
                raise
