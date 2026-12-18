import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.modules.inspections import service as inspection_service_module
from app.modules.inspections.service import InspectionService


def _service_with_query_error(error, monkeypatch):
    service = InspectionService.__new__(InspectionService)
    monkeypatch.setattr(
        service,
        "db",
        SimpleNamespace(
            scalars=Mock(
                side_effect=OperationalError(
                    "SELECT ai_service_key FROM common_config_options",
                    {},
                    error,
                )
            )
        ),
        raising=False,
    )
    return service


def test_ai_presets_fallback_only_for_missing_migration_column(monkeypatch):
    service = _service_with_query_error(
        sqlite3.OperationalError(
            "no such column: common_config_options.ai_service_key"
        ),
        monkeypatch,
    )

    assert service.get_ai_presets() == inspection_service_module.APP_TYPE_IMAGE_TYPES


def test_ai_presets_propagate_unrelated_database_failures(monkeypatch):
    service = _service_with_query_error(
        sqlite3.OperationalError("database is locked"),
        monkeypatch,
    )

    with pytest.raises(OperationalError, match="database is locked"):
        service.get_ai_presets()
