from datetime import date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.main import app as _app  # noqa: F401 - register related SQLAlchemy models
from app.modules.configuration_versioning.models import ConfigVersionHistory
from app.modules.audit_logs.enums import OperationType
from app.modules.standards_profiles import service as standards_service
from app.modules.standards_profiles.models import StandardsProfileVersion


def _version():
    return StandardsProfileVersion(
        id=uuid4(),
        severity_profile_id=uuid4(),
        version_number=2,
        edit_number=1,
        name="Electrical safety",
        standard_identifier="IEC",
        standard_edition="2024",
        standard_locator="Clause 5",
        effective_from=date(2026, 1, 1),
        rules={"bands": []},
        supersedes_id=None,
        copied_from_id=None,
        approved_by=None,
        approved_at=None,
        discarded_at=None,
        created_at=datetime(2026, 1, 1),
        updated_at=datetime(2026, 1, 1),
    )


def _audit_spy(monkeypatch):
    calls = []

    class AuditLog:
        def __init__(self, _db):
            pass

        def save_log(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(standards_service, "ApplicationLogService", AuditLog)
    return calls


def test_record_persists_version_history_and_application_audit(monkeypatch):
    version = _version()
    actor = SimpleNamespace(id=uuid4(), email="admin@example.com")
    saved = []
    cleared = []
    histories = []
    audit = _audit_spy(monkeypatch)
    monkeypatch.setattr(
        standards_service.StandardsProfileRepository,
        "save_version",
        staticmethod(lambda db, item: saved.append((db, item))),
    )
    monkeypatch.setattr(
        standards_service.ConfigVersionRepository,
        "clear_current_versions",
        staticmethod(lambda *args: cleared.append(args)),
    )
    monkeypatch.setattr(
        standards_service.ConfigVersionRepository,
        "add_history",
        staticmethod(lambda db, item: histories.append((db, item))),
    )
    service = standards_service.StandardsProfileService(object())

    service._record(version, actor, "CREATE")

    assert saved == [(service.db, version)]
    assert cleared == [(service.db, standards_service.HISTORY_ENTITY, version.id)]
    history = histories[0][1]
    assert isinstance(history, ConfigVersionHistory)
    assert history.operation == "CREATE"
    assert history.is_current_version is True
    assert history.snapshot["name"] == version.name
    assert history.changes is None
    assert audit[0]["operation"] == OperationType.CREATE
    assert audit[0]["message"].startswith("Created draft: Standards Profile")


@pytest.mark.parametrize(
    ("operation", "previous", "expected_operation", "message_part"),
    [
        ("CREATE", None, OperationType.CREATE, "Created draft"),
        ("UPDATE", "same", OperationType.UPDATE, "Updated draft"),
        ("APPROVE", None, OperationType.UPDATE, "Approved"),
        ("DISCARD", None, OperationType.DELETE, "Discarded draft"),
        ("RESTORE", None, OperationType.CREATE, "Restored version"),
        ("RESTORE", "changed", OperationType.UPDATE, "Restored version"),
    ],
)
def test_record_application_audit_maps_actions_and_rule_changes(
    monkeypatch, operation, previous, expected_operation, message_part
):
    version = _version()
    actor = SimpleNamespace(id=uuid4(), email="admin@example.com")
    snapshot = {
        "name": version.name,
        "severity_profile_id": str(version.severity_profile_id),
        "version_number": version.version_number,
        "standard_identifier": version.standard_identifier,
        "standard_edition": version.standard_edition,
        "standard_locator": version.standard_locator,
        "effective_from": version.effective_from.isoformat(),
        "supersedes_id": None,
        "copied_from_id": str(uuid4()),
        "approved_by": None,
        "approved_at": None,
        "discarded_at": None,
        "rules": version.rules,
    }
    previous_value = None
    if previous is not None:
        previous_value = dict(snapshot)
        if previous == "changed":
            previous_value["rules"] = {
                "bands": [{"id": str(uuid4()), "priority": 1, "severity": "Low"}]
            }
        else:
            previous_value["rules"] = version.rules
    audit = _audit_spy(monkeypatch)
    monkeypatch.setattr(
        standards_service.ConfigVersionService,
        "calculate_changes",
        staticmethod(lambda *_args: {"name": "changed"}),
    )
    service = standards_service.StandardsProfileService(object())

    service._record_application_audit(
        version,
        actor,
        operation,
        previous_value,
        snapshot,
    )

    assert audit[0]["operation"] == expected_operation
    assert message_part in audit[0]["message"]
    assert audit[0]["latest_value"]["name"] == version.name
    if previous == "changed":
        assert audit[0]["message"].endswith("Severity rules changed.")
