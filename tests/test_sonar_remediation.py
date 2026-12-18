import asyncio
import io
import ssl
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import UploadFile
from sqlalchemy import (
    Column,
    DateTime,
    MetaData,
    Table,
    create_engine,
    event,
    insert,
    select,
    update,
)
from sqlalchemy.orm import Session

from app.common import utils
from app.common.malware import malware_scanner
from app.common.malware.malware_scanner import ClamAVScanner, ScanResult
from app.common.reference_data import router as reference_data_router
from app.core import minio_client as minio_client_module
from app.core import security
from app.core.exceptions import (
    MalwareDetectedException,
    MalwareScanServiceUnavailableException,
)
from app.modules.auth import router as auth_router
from app.modules.competencies import repository as competency_repository_module
from app.modules.competencies.models import (
    ProfessionalProfileCertificate,
    UserProfessionalProfile,
    UserProfessionalProfileApplicationType,
)
from app.modules.competencies.repository import CompetencyRepository
from app.modules.configuration import service as configuration_service_module
from app.modules.configuration.models import (
    ConfigMaster,
    ThermalCameraProfile,
)
from app.modules.configuration.repository import ThermalCameraProfileRepository
from app.modules.configuration.schemas import DropdownOptionUpdate
from app.modules.configuration.service import (
    DropdownOptionService,
    TicketWorkflowService,
)
from app.modules.configuration_versioning.models import ConfigVersionHistory
from app.modules.email_notifications import service as email_service_module
from app.modules.email_notifications.models import EmailNotification
from app.modules.email_notifications.repository import EmailNotificationRepository
from app.modules.inspection_bulk_upload.pairing_service import (
    ImageMetadata,
    ImagePairingService,
    ImageType,
    _extract_sequence,
)
from app.modules.recommendation_library.models import (
    ApplicationDefectClassMapping,
    RecommendationLibraryEntry,
)
from app.modules.replacement_cameras import service as replacement_service_module
from app.modules.replacement_cameras.models import ReplacementCameraRequest
from app.modules.report_access_logs.models import ReportAccessLog
from app.modules.roles import seed_permissions as roles_seed
from app.modules.severity_configuration import router as severity_router
from app.modules.severity_configuration import service as severity_service_module
from app.modules.severity_configuration.models import DefectClass, SeverityConfiguration
from app.modules.severity_configuration.repository import (
    SeverityConfigurationRepository,
)
from app.modules.severity_configuration.service import SeverityConfigurationService


def test_utc_now_is_naive_utc_and_generated_at_call_time():
    before = datetime.now(UTC).replace(tzinfo=None)
    first = utils.utc_now()
    second = utils.utc_now()
    after = datetime.now(UTC).replace(tzinfo=None)

    assert before <= first <= second <= after
    assert first.tzinfo is None


@pytest.mark.parametrize(
    "model",
    [
        ThermalCameraProfile,
        ConfigMaster,
        ConfigVersionHistory,
        UserProfessionalProfile,
        UserProfessionalProfileApplicationType,
        ProfessionalProfileCertificate,
        ApplicationDefectClassMapping,
        RecommendationLibraryEntry,
        ReplacementCameraRequest,
        ReportAccessLog,
        DefectClass,
        SeverityConfiguration,
    ],
)
def test_model_timestamp_defaults_are_callable_naive_utc(model):
    timestamp_columns = [
        column
        for column in model.__table__.columns
        if isinstance(column.type, DateTime)
        and (
            (column.default is not None and column.default.is_callable)
            or (column.onupdate is not None and column.onupdate.is_callable)
        )
    ]

    assert timestamp_columns
    for column in timestamp_columns:
        if column.default is not None and column.default.is_callable:
            assert column.default.arg(None).tzinfo is None
        if column.onupdate is not None and column.onupdate.is_callable:
            assert column.onupdate.arg(None).tzinfo is None


def test_sqlalchemy_timestamp_callback_runs_at_insert_and_update_time():
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    table = Table(
        "utc_timestamp_probe",
        metadata,
        Column("id", DateTime, primary_key=True),
        Column("created_at", DateTime, nullable=False, default=utils.utc_now),
        Column(
            "updated_at",
            DateTime,
            nullable=False,
            default=utils.utc_now,
            onupdate=utils.utc_now,
        ),
    )
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(insert(table).values(id=datetime(2026, 1, 1)))
        first = connection.execute(select(table)).one()
        connection.execute(
            update(table)
            .where(table.c.id == datetime(2026, 1, 1))
            .values(id=datetime(2026, 1, 2))
        )
        updated = connection.execute(select(table)).one()

    assert first.created_at.tzinfo is None
    assert first.updated_at.tzinfo is None
    assert updated.updated_at >= first.updated_at


def test_tls_context_requires_ca_and_hostname_validation(monkeypatch, tmp_path):
    default_context = utils.create_tls_context()
    assert default_context.verify_mode == ssl.CERT_REQUIRED
    assert default_context.check_hostname is True

    ca_bundle = tmp_path / "approved-ca.pem"
    ca_bundle.write_text("test CA bundle path", encoding="utf-8")
    create_context = Mock(wraps=ssl.create_default_context)
    monkeypatch.setattr(utils.ssl, "create_default_context", create_context)

    with pytest.raises(ssl.SSLError):
        utils.create_tls_context(str(ca_bundle))
    create_context.assert_called_once_with(cafile=str(ca_bundle))


def test_minio_http_pool_requires_trusted_tls_certificates():
    pool_options = minio_client_module._http_client.connection_pool_kw

    assert pool_options["cert_reqs"] == "CERT_REQUIRED"
    assert pool_options["ca_certs"]


class SMTPStub:
    def __init__(self, *, tls_error=None, refused=None, events=None):
        self.tls_error = tls_error
        self.refused = refused or {}
        self.events = events if events is not None else []
        self.context = None
        self.message_sent = False
        self.closed = False
        self.starttls_calls = 0
        self.sender = None
        self.recipients = None

    def starttls(self, *, context):
        self.events.append("starttls")
        self.starttls_calls += 1
        self.context = context
        if self.tls_error:
            raise self.tls_error

    def login(self, *_args):
        self.events.append("login")
        return None

    def send_message(self, message, *, from_addr, to_addrs):
        self.events.append("send_message")
        self.sender = from_addr
        self.recipients = to_addrs
        self.message_sent = True
        return self.refused

    def quit(self):
        self.events.append("quit")
        self.closed = True

    def close(self):
        self.events.append("close")
        self.closed = True


def _email_notification():
    return EmailNotification(
        id=uuid4(),
        event_type="GENERAL",
        entity_type=None,
        entity_id=None,
        recipient_email="recipient@example.com",
        cc_emails=[],
        bcc_emails=[],
        body="Test email",
        subject="ThermalAI test",
        status="PENDING",
        attempt_count=0,
        last_error=None,
        created_at=datetime(2026, 1, 1),
        sent_at=None,
    )


@pytest.fixture
def email_db():
    import app.main  # noqa: F401 - register related SQLAlchemy models

    engine = create_engine("sqlite://")
    EmailNotification.__table__.create(engine)
    with Session(engine, expire_on_commit=False) as db:
        yield db
    engine.dispose()


def _persist_email(db):
    notification = _email_notification()
    db.add(notification)
    db.commit()
    return notification


def _configure_email_delivery(monkeypatch, smtp_factory):
    monkeypatch.setattr(email_service_module.settings, "EMAIL_ENABLED", True)
    monkeypatch.setattr(email_service_module.settings, "EMAIL_MAX_RETRIES", 3)
    monkeypatch.setattr(email_service_module.settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(email_service_module.settings, "SMTP_PORT", 587)
    monkeypatch.setattr(email_service_module.settings, "SMTP_USERNAME", "sender")
    monkeypatch.setattr(email_service_module.settings, "SMTP_PASSWORD", "test-password")
    monkeypatch.setattr(email_service_module.settings, "SMTP_TIMEOUT_SECONDS", 15)
    monkeypatch.setattr(
        email_service_module.settings, "SMTP_FROM_EMAIL", "sender@example.com"
    )
    monkeypatch.setattr(email_service_module.settings, "SMTP_CA_BUNDLE", "")
    monkeypatch.setattr(email_service_module.smtplib, "SMTP", smtp_factory)


def test_email_delivery_uses_verified_starttls_and_sends(monkeypatch, email_db):
    notification = _persist_email(email_db)
    events = []
    smtp = SMTPStub(events=events)
    event.listen(email_db, "before_commit", lambda _session: events.append("commit"))

    def smtp_factory(*_args, **_kwargs):
        events.append("smtp")
        return smtp

    _configure_email_delivery(monkeypatch, smtp_factory)
    email_service_module.EmailService._send_pending(email_db, notification.id)

    email_db.refresh(notification)
    assert events.index("commit") < events.index("smtp")
    assert smtp.context.verify_mode == ssl.CERT_REQUIRED
    assert smtp.context.check_hostname is True
    assert smtp.starttls_calls == 1
    assert smtp.message_sent
    assert smtp.sender == "sender@example.com"
    assert smtp.recipients == ["recipient@example.com"]
    assert smtp.closed
    assert notification.status == "SENT"
    assert notification.attempt_count == 1
    assert events.index("send_message") < events.index("commit", 1)


def test_email_delivery_does_not_fall_back_when_tls_validation_fails(
    monkeypatch, email_db
):
    notification = _persist_email(email_db)
    failure = ssl.SSLCertVerificationError("certificate validation failed")
    events = []
    smtp = SMTPStub(tls_error=failure, events=events)
    event.listen(email_db, "before_commit", lambda _session: events.append("commit"))

    def smtp_factory(*_args, **_kwargs):
        events.append("smtp")
        return smtp

    _configure_email_delivery(monkeypatch, smtp_factory)
    email_service_module.EmailService._send_pending(email_db, notification.id)

    email_db.refresh(notification)
    assert events.index("commit") < events.index("smtp")
    assert smtp.context.verify_mode == ssl.CERT_REQUIRED
    assert smtp.context.check_hostname is True
    assert smtp.starttls_calls == 1
    assert not smtp.message_sent
    assert "send_message" not in events
    assert smtp.closed
    assert notification.status == "FAILED"
    assert notification.attempt_count == 1


def test_access_token_uses_hs256_and_expiry(monkeypatch):
    secret = "test-only-signing-secret-with-sufficient-length"
    monkeypatch.setattr(security.settings, "JWT_SECRET_KEY", secret)
    monkeypatch.setattr(security.settings, "JWT_ALGORITHM", "HS256")
    token = security.create_access_token(uuid4(), uuid4())

    claims = security.jwt.decode(token, secret, algorithms=["HS256"])
    assert claims["user_id"]
    assert claims["sid"]
    assert claims["exp"] > claims["iat"]

    expired = security.create_access_token(
        uuid4(),
        uuid4(),
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    with pytest.raises(security.jwt.ExpiredSignatureError):
        security.jwt.decode(expired, secret, algorithms=["HS256"])


def test_auth_router_session_id_accepts_valid_token_and_rejects_invalid(
    monkeypatch,
):
    from fastapi.security import HTTPAuthorizationCredentials

    secret = "test-only-signing-secret-with-sufficient-length"
    monkeypatch.setattr(auth_router.settings, "JWT_SECRET_KEY", secret)
    monkeypatch.setattr(auth_router.settings, "JWT_ALGORITHM", "HS256")
    session_id = uuid4()
    token = security.jwt.encode({"sid": str(session_id)}, secret, algorithm="HS256")

    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials=token,
    )
    assert auth_router._get_session_id(credentials) == session_id

    invalid_credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials="not-a-jwt",
    )
    with pytest.raises(auth_router.AppException) as error:
        auth_router._get_session_id(invalid_credentials)
    assert error.value.status_code == 401


@pytest.mark.parametrize(
    ("timestamp", "zone", "expected_offset"),
    [
        (datetime(2026, 1, 1, 12), "Asia/Kolkata", timedelta(hours=5, minutes=30)),
        (datetime(2026, 7, 1, 12), "America/Los_Angeles", timedelta(hours=-7)),
    ],
)
def test_timezone_conversion_interprets_naive_input_as_utc(
    timestamp, zone, expected_offset
):
    converted = utils.to_timezone(timestamp, zone)

    assert converted is not None
    assert converted.utcoffset() == expected_offset


def test_timezone_utilities_validate_invalid_names_and_keep_naive_contract():
    assert utils.validate_timezone("Asia/Kolkata") == "Asia/Kolkata"
    with pytest.raises(ValueError, match="Invalid timezone"):
        utils.validate_timezone("Not/A_Timezone")

    local_now = utils.now_in_timezone("Asia/Kolkata")
    assert local_now.tzinfo is None
    assert utils.now_in_timezone(None).tzinfo is None


def test_timezone_reference_api_is_sorted_and_has_country_codes():
    reference_data_router._get_timezone_items.cache_clear()
    result = reference_data_router.list_timezones()["items"]

    assert result[0]["value"] == "UTC"
    india = next(item for item in result if item["value"] == "Asia/Kolkata")
    assert india["country_codes"] == ["IN"]
    assert result == sorted(
        result,
        key=lambda item: (
            item["value"] != "UTC",
            item["value"].casefold(),
        ),
    )
    reference_data_router._get_timezone_items.cache_clear()


def test_timezone_reference_api_falls_back_when_tzdata_table_is_missing(
    monkeypatch,
):
    reference_data_router._get_timezone_items.cache_clear()
    monkeypatch.setattr(
        reference_data_router.resources,
        "files",
        lambda _package: (_ for _ in ()).throw(ModuleNotFoundError()),
    )
    monkeypatch.setattr(
        reference_data_router,
        "available_timezones",
        lambda: {"UTC", "Asia/Kolkata"},
    )

    items = reference_data_router._get_timezone_items()
    india = next(item for item in items if item["value"] == "Asia/Kolkata")

    assert items[0]["value"] == "UTC"
    assert india["country_codes"] == []
    reference_data_router._get_timezone_items.cache_clear()


class ClamAVSocketStub:
    def __init__(self, response):
        self.response = response
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def settimeout(self, _timeout):
        return None

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, _size):
        response, self.response = self.response, b""
        return response


def _enable_scanner(monkeypatch):
    monkeypatch.setattr(malware_scanner.settings, "MALWARE_SCAN_ENABLED", True)
    monkeypatch.setattr(malware_scanner.settings, "CLAMAV_ENABLED", True)


@pytest.mark.parametrize(
    ("response", "is_clean", "threat"),
    [
        (b"stream: OK\0", True, None),
        (b"stream: Eicar-Signature FOUND\0", False, "Eicar-Signature"),
    ],
)
def test_clamav_scan_parses_clean_and_infected_responses(
    monkeypatch, response, is_clean, threat
):
    _enable_scanner(monkeypatch)
    sock = ClamAVSocketStub(response)
    monkeypatch.setattr(
        malware_scanner.socket,
        "create_connection",
        lambda *_args, **_kwargs: sock,
    )

    result = ClamAVScanner().scan_bytes(b"sample", "test.bin")

    assert result.is_clean is is_clean
    assert result.threat_name == threat
    assert result.file_size_bytes == 6
    assert sock.sent[0] == b"zINSTREAM\0"


def test_clamav_scanner_connection_timeout_fails_closed(monkeypatch):
    _enable_scanner(monkeypatch)
    monkeypatch.setattr(
        malware_scanner.socket,
        "create_connection",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError()),
    )

    with pytest.raises(MalwareScanServiceUnavailableException):
        ClamAVScanner().scan_bytes(b"payload", "timeout.bin")


def test_clamav_health_commands_fail_closed_on_connection_errors(monkeypatch):
    _enable_scanner(monkeypatch)
    monkeypatch.setattr(
        malware_scanner.socket,
        "create_connection",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("offline")),
    )
    scanner = ClamAVScanner()

    with pytest.raises(MalwareScanServiceUnavailableException):
        scanner.ping()
    with pytest.raises(MalwareScanServiceUnavailableException):
        scanner.get_version()


def test_clamav_scanner_rejects_malformed_response_and_oversize_upload(
    monkeypatch,
):
    _enable_scanner(monkeypatch)
    sock = ClamAVSocketStub(b"unexpected response\0")
    monkeypatch.setattr(
        malware_scanner.socket,
        "create_connection",
        lambda *_args, **_kwargs: sock,
    )
    with pytest.raises(MalwareScanServiceUnavailableException):
        ClamAVScanner().scan_bytes(b"data", "bad-response.bin")

    with pytest.raises(ValueError, match="configured size limit"):
        ClamAVScanner()._scan_chunked(io.BytesIO(b"too large"), "oversize.bin", 2)


def test_clamav_scanner_rejects_non_utf8_daemon_response(monkeypatch):
    _enable_scanner(monkeypatch)
    sock = ClamAVSocketStub(b"\xff")
    monkeypatch.setattr(
        malware_scanner.socket,
        "create_connection",
        lambda *_args, **_kwargs: sock,
    )

    with pytest.raises(MalwareScanServiceUnavailableException):
        ClamAVScanner().scan_bytes(b"sample", "bad-encoding.bin")


def test_async_upload_scan_rejects_detected_malware_and_rewinds_file(monkeypatch):
    scanner = ClamAVScanner()
    monkeypatch.setattr(
        scanner,
        "_scan_chunked",
        lambda *_args, **_kwargs: ScanResult(
            is_clean=False,
            threat_name="Eicar-Signature",
            file_size_bytes=6,
        ),
    )
    upload = UploadFile(filename="sample.bin", file=io.BytesIO(b"sample"))

    with pytest.raises(MalwareDetectedException):
        asyncio.run(scanner.scan_upload_file(upload))

    assert upload.file.tell() == 0


def test_competency_profile_type_replacement_sets_naive_ordered_timestamps(
    monkeypatch,
):
    added = []

    db = SimpleNamespace(
        add=added.append,
        flush=Mock(),
    )
    repository = CompetencyRepository(db)
    monkeypatch.setattr(
        repository, "delete_profile_application_types", lambda _id: None
    )
    monkeypatch.setattr(
        competency_repository_module,
        "UserProfessionalProfileApplicationType",
        lambda **values: SimpleNamespace(**values),
    )
    repository.set_profile_application_types(uuid4(), [uuid4(), uuid4()])

    assert len(added) == 2
    assert added[0].created_at.tzinfo is None
    assert added[1].created_at - added[0].created_at == timedelta(microseconds=1)
    db.flush.assert_called_once()


def test_configuration_profile_repository_timestamp_mutations_are_naive_utc():
    profile_id = uuid4()
    selected = SimpleNamespace(id=profile_id, updated_at=None)
    other_default = SimpleNamespace(id=uuid4(), updated_at=None)

    class ScalarResults:
        def all(self):
            return [other_default, selected]

    db = SimpleNamespace(
        scalar=Mock(return_value=selected),
        scalars=Mock(return_value=ScalarResults()),
        flush=Mock(),
    )

    result = ThermalCameraProfileRepository.set_default_profile(db, profile_id)
    assert result is selected
    assert selected.is_default is True
    assert other_default.is_default is False
    assert selected.updated_at.tzinfo is None
    assert other_default.updated_at.tzinfo is None

    cleared = ThermalCameraProfileRepository.clear_default_profile(db)
    assert cleared is selected
    assert selected.is_default is False
    assert selected.updated_at.tzinfo is None

    ThermalCameraProfileRepository.update_status(db, selected, True)
    assert selected.is_active is True
    assert selected.updated_at.tzinfo is None

    ThermalCameraProfileRepository.update_approval(db, selected, True)
    assert selected.is_approved is True
    assert selected.updated_at.tzinfo is None


def test_severity_configuration_status_update_assigns_naive_utc(monkeypatch):
    record = SimpleNamespace(
        id=uuid4(),
        name="Test configuration",
        status="INACTIVE",
        updated_at=None,
    )
    monkeypatch.setattr(
        severity_service_module.SeverityConfigurationRepository,
        "get_by_id",
        lambda *_args: record,
    )
    db = SimpleNamespace(
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    service = SeverityConfigurationService.__new__(SeverityConfigurationService)
    service.db = db
    monkeypatch.setattr(
        service,
        "_severity_to_audit_dict",
        lambda value: {"status": value.status},
    )
    monkeypatch.setattr(service, "_save_severity_audit_log", lambda **_kwargs: None)

    result = service.update_status(record.id, "ACTIVE")

    assert result["success"] is True
    assert record.updated_at.tzinfo is None
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(record)


def test_category_creation_stores_naive_utc_timestamp(monkeypatch):
    monkeypatch.setattr(
        configuration_service_module,
        "TicketStatusCategory",
        lambda **values: SimpleNamespace(**values, id=uuid4()),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_category_by_name",
        staticmethod(lambda *_args: None),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_next_category_sort_order",
        staticmethod(lambda *_args: 4),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "create_category",
        staticmethod(lambda _db, category: category),
    )

    class VersionServiceStub:
        def __init__(self, _db):
            pass

        def record_initial_version(self, *_args):
            return None

    monkeypatch.setattr(
        configuration_service_module,
        "ConfigVersionService",
        VersionServiceStub,
    )
    monkeypatch.setattr(
        configuration_service_module,
        "TicketStatusCategoryResponse",
        SimpleNamespace(model_validate=lambda value, **_kwargs: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "model_to_audit_dict",
        lambda _value: {},
    )
    db = SimpleNamespace(
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    service = configuration_service_module.CategoryService.__new__(
        configuration_service_module.CategoryService
    )
    service.db = db
    service.audit_service = SimpleNamespace(save_log=Mock())
    data = SimpleNamespace(
        name="General Category",
        description="",
        sort_order=4,
    )

    created = service.create(data, SimpleNamespace(email="user@example.com"))

    assert created.name == "GENERAL_CATEGORY"
    assert created.created_at.tzinfo is None
    assert created.updated_at.tzinfo is None
    db.commit.assert_called_once()


def _patch_category_version_service(monkeypatch, category):
    class VersionServiceStub:
        def __init__(self, _db):
            pass

        def lock_entity_for_update(self, *_args):
            return category

        def ensure_baseline_for_existing(self, *_args):
            return None

        def create_snapshot(self, *_args):
            return {"name": category.name}

        def record_updated_version(self, *_args):
            return None

    monkeypatch.setattr(
        configuration_service_module,
        "ConfigVersionService",
        VersionServiceStub,
    )


def test_category_update_stores_naive_utc_timestamp(monkeypatch):
    category = SimpleNamespace(
        id=uuid4(),
        name="GENERAL",
        description="Old",
        sort_order=1,
        is_active=True,
        version=1,
        statuses=[],
    )
    _patch_category_version_service(monkeypatch, category)
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_category",
        staticmethod(lambda *_args: category),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "update_category",
        staticmethod(lambda _db, value: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "model_to_audit_dict",
        lambda value: {"name": value.name, "description": value.description},
    )
    monkeypatch.setattr(
        configuration_service_module,
        "TicketStatusCategoryResponse",
        SimpleNamespace(model_validate=lambda value, **_kwargs: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "calculate_changes",
        lambda *_args: [],
    )
    db = SimpleNamespace(
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    service = configuration_service_module.CategoryService.__new__(
        configuration_service_module.CategoryService
    )
    service.db = db
    service.audit_service = SimpleNamespace(save_log=Mock())
    updated = service.update(
        category.id,
        SimpleNamespace(name=None, description="Updated", is_active=None),
        SimpleNamespace(email="user@example.com"),
    )

    assert updated is category
    assert category.description == "Updated"
    assert category.updated_at.tzinfo is None
    db.commit.assert_called_once()


def test_category_delete_stores_naive_utc_timestamp(monkeypatch):
    category = SimpleNamespace(
        id=uuid4(),
        name="GENERAL",
        description="Old",
        sort_order=1,
        is_active=True,
        statuses=[],
    )
    _patch_category_version_service(monkeypatch, category)
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_category",
        staticmethod(lambda *_args: category),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "update_category",
        staticmethod(lambda _db, value: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "model_to_audit_dict",
        lambda value: {"name": value.name},
    )
    db = SimpleNamespace(
        commit=Mock(),
        rollback=Mock(),
    )
    service = configuration_service_module.CategoryService.__new__(
        configuration_service_module.CategoryService
    )
    service.db = db
    service.audit_service = SimpleNamespace(save_log=Mock())

    service.delete(category.id, SimpleNamespace(email="user@example.com"))

    assert category.is_active is False
    assert category.updated_at.tzinfo is None
    db.commit.assert_called_once()


def test_ticket_status_creation_stores_naive_utc_timestamp(monkeypatch):

    category_id = uuid4()
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_category",
        staticmethod(lambda *_args: SimpleNamespace(is_active=True)),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_status_by_name",
        staticmethod(lambda *_args: None),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "create_status",
        staticmethod(lambda _db, value: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "TicketStatus",
        lambda **values: SimpleNamespace(**values, id=uuid4()),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "TicketStatusResponse",
        SimpleNamespace(model_validate=lambda value, **_kwargs: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "_status_response",
        lambda value: value,
    )

    class VersionServiceStub:
        def __init__(self, _db):
            pass

        def record_initial_version(self, *_args):
            return None

    monkeypatch.setattr(
        configuration_service_module,
        "ConfigVersionService",
        VersionServiceStub,
    )
    monkeypatch.setattr(
        configuration_service_module,
        "model_to_audit_dict",
        lambda _value: {},
    )
    db = SimpleNamespace(
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    service = configuration_service_module.TicketWorkflowService.__new__(
        configuration_service_module.TicketWorkflowService
    )
    service.db = db
    service.audit_service = SimpleNamespace(save_log=Mock())
    created = service.create_status(
        SimpleNamespace(
            category_id=category_id,
            name="inspected",
            is_initial=False,
            is_terminal=False,
            sort_order=2,
        ),
        SimpleNamespace(email="user@example.com"),
    )

    assert created.created_at.tzinfo is None
    assert created.updated_at is None
    db.commit.assert_called_once()


def test_ticket_status_update_stores_naive_utc_timestamp(monkeypatch):
    category_id = uuid4()
    status_id = uuid4()
    record = SimpleNamespace(
        id=status_id,
        name="OPEN",
        category_id=category_id,
        is_initial=False,
        is_terminal=False,
        sort_order=1,
        is_active=True,
        version=1,
    )
    _patch_category_version_service(monkeypatch, record)
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_status",
        staticmethod(lambda *_args: record),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "update_status",
        staticmethod(lambda _db, value: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "model_to_audit_dict",
        lambda value: {"name": value.name},
    )
    monkeypatch.setattr(
        configuration_service_module,
        "calculate_changes",
        lambda *_args: [],
    )
    monkeypatch.setattr(
        configuration_service_module,
        "TicketStatusResponse",
        SimpleNamespace(model_validate=lambda value, **_kwargs: value),
    )
    monkeypatch.setattr(
        configuration_service_module, "_status_response", lambda value: value
    )
    db = SimpleNamespace(
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    service = TicketWorkflowService.__new__(TicketWorkflowService)
    service.db = db
    service.audit_service = SimpleNamespace(save_log=Mock())
    updated = service.update_status(
        status_id,
        SimpleNamespace(
            name=None,
            category_id=None,
            is_initial=None,
            is_terminal=None,
            sort_order=None,
        ),
        SimpleNamespace(email="user@example.com"),
    )

    assert updated is record
    assert record.updated_at.tzinfo is None
    db.commit.assert_called_once()


def test_dropdown_option_create_update_and_delete_use_naive_utc(monkeypatch):
    monkeypatch.setattr(
        configuration_service_module,
        "DropdownOption",
        lambda **values: SimpleNamespace(**values, id=uuid4()),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "DropdownOptionResponse",
        SimpleNamespace(model_validate=lambda value, **_kwargs: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "model_to_audit_dict",
        lambda value: {"value": value.value},
    )
    monkeypatch.setattr(
        configuration_service_module,
        "calculate_changes",
        lambda *_args: [],
    )

    class VersionServiceStub:
        def __init__(self, _db):
            pass

        def lock_entity_for_update(self, *_args):
            return option

        def ensure_baseline_for_existing(self, *_args):
            return None

        def create_snapshot(self, *_args):
            return {"value": option.value}

        def record_initial_version(self, *_args):
            return None

        def record_updated_version(self, *_args):
            return None

    monkeypatch.setattr(
        configuration_service_module,
        "ConfigVersionService",
        VersionServiceStub,
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_dropdown_option_by_value",
        staticmethod(lambda *_args: None),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "get_dropdown_option_by_sort_order",
        staticmethod(lambda *_args: None),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "create_dropdown_option",
        staticmethod(lambda _db, value: value),
    )
    monkeypatch.setattr(
        configuration_service_module.TicketWorkflowRepository,
        "update_dropdown_option",
        staticmethod(lambda _db, value: value),
    )
    monkeypatch.setattr(
        configuration_service_module,
        "DropdownOptionDeleteResponse",
        lambda **values: SimpleNamespace(**values),
    )
    db = SimpleNamespace(
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    service = DropdownOptionService.__new__(DropdownOptionService)
    service.db = db
    service.audit_service = SimpleNamespace(save_log=Mock())
    monkeypatch.setattr(service, "_validate_dropdown_key", lambda _key: None)
    user = SimpleNamespace(email="user@example.com")

    created = service.create_option(
        "test_key",
        SimpleNamespace(value="FIRST", description="First", sort_order=1),
        user,
    )
    assert created.created_at.tzinfo is None
    assert created.updated_at.tzinfo is None

    option = SimpleNamespace(
        id=uuid4(),
        dropdown_key="test_key",
        value="FIRST",
        description="First",
        sort_order=1,
        is_active=True,
    )
    updated = service.update_option(
        "test_key",
        option.id,
        # The real update schema exposes model_fields_set, which the service reads.
        DropdownOptionUpdate(value="SECOND", description="Updated"),
        user,
    )
    assert updated is option
    assert option.updated_at.tzinfo is None

    service.delete_option("test_key", option.id, user)
    assert option.is_active is False
    assert option.updated_at.tzinfo is None


def test_replacement_request_creation_assigns_naive_utc_timestamps(monkeypatch):

    ticket = SimpleNamespace(id=uuid4(), camera_profile_id=uuid4())
    current_user = SimpleNamespace(id=uuid4())
    added = []
    db = SimpleNamespace(
        scalar=Mock(return_value=None),
        add=added.append,
        flush=Mock(),
    )
    service = replacement_service_module.ReplacementCameraService.__new__(
        replacement_service_module.ReplacementCameraService
    )
    service.db = db
    monkeypatch.setattr(service, "_ticket_or_404", lambda _id: ticket)
    monkeypatch.setattr(service, "_assert_ticket_access", lambda *_args: None)
    monkeypatch.setattr(
        service,
        "_notify_admins_replacement_request",
        lambda **_kwargs: None,
    )
    data = SimpleNamespace(
        request_type="NEW_PROFILE",
        replacement_camera=SimpleNamespace(
            manufacturer="Example",
            model="Camera",
            resolution_width=320,
            resolution_height=240,
            default_emissivity=0.95,
            accuracy="2%",
            supported_formats=["JPEG"],
        ),
        replacement_reason="Existing camera is damaged",
    )

    created = service.create_for_ticket(ticket.id, data, current_user)

    assert added == [created]
    assert created.submitted_at.tzinfo is None
    assert created.updated_at.tzinfo is None
    assert db.flush.call_count == 2


def test_replacement_request_approval_assigns_naive_utc_timestamps(monkeypatch):

    ticket_id = uuid4()
    original_profile_id = uuid4()
    ticket = SimpleNamespace(
        id=ticket_id,
        camera_profile_id=original_profile_id,
        is_deleted=False,
        assigned_site_engineer_id=None,
    )
    request = SimpleNamespace(
        id=uuid4(),
        ticket_id=ticket_id,
        status="PENDING_APPROVAL",
        request_type="NEW_PROFILE",
        existing_camera_profile_id=original_profile_id,
        replacement_profile_id=None,
        manufacturer="Example",
        model="Camera",
        resolution_width=320,
        resolution_height=240,
        default_emissivity=0.95,
        accuracy="2%",
        supported_format="JPEG",
    )
    added = []
    db = SimpleNamespace(
        refresh=Mock(),
        scalar=Mock(return_value=None),
        add=added.append,
        flush=Mock(),
    )
    service = replacement_service_module.ReplacementCameraService.__new__(
        replacement_service_module.ReplacementCameraService
    )
    service.db = db
    monkeypatch.setattr(
        service,
        "get_for_admin",
        lambda *_args, **_kwargs: request,
    )
    monkeypatch.setattr(service, "_ticket_or_404", lambda _id: ticket)
    user = SimpleNamespace(id=uuid4())

    approved = service.approve(request.id, user)

    assert approved is request
    assert request.status == "APPROVED"
    assert request.reviewed_at.tzinfo is None
    assert request.updated_at.tzinfo is None
    assert added[0].created_at.tzinfo is None
    assert added[0].updated_at.tzinfo is None


def test_dropdown_option_create_update_and_deactivate_assign_utc(monkeypatch):

    option_id = uuid4()
    added = []
    create_db = SimpleNamespace(
        scalar=Mock(return_value=None),
        add=added.append,
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    created = severity_router._create_dropdown_option(
        create_db,
        dropdown_key="classification_scheme",
        value="iec",
        description=None,
    )
    assert added[0].created_at.tzinfo is None
    assert added[0].updated_at.tzinfo is None

    existing = SimpleNamespace(
        id=option_id,
        dropdown_key="classification_scheme",
        value="OLD",
        description="Old",
        is_active=True,
    )
    update_db = SimpleNamespace(
        scalar=Mock(side_effect=[existing, None]),
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    severity_router._update_dropdown_option(
        update_db,
        option_id=option_id,
        dropdown_key="classification_scheme",
        data=SimpleNamespace(value="NEW", description="Updated"),
    )
    assert existing.updated_at.tzinfo is None

    deactivate_db = SimpleNamespace(
        scalar=Mock(return_value=existing),
        commit=Mock(),
        rollback=Mock(),
    )
    severity_router._deactivate_dropdown_option(
        deactivate_db,
        option_id=option_id,
        dropdown_key="classification_scheme",
    )
    assert existing.is_active is False
    assert existing.updated_at.tzinfo is None


def test_classification_and_defect_class_crud_sets_naive_utc(monkeypatch):

    monkeypatch.setattr(severity_router, "_dc_to_dict", lambda value: value)
    added = []
    db = SimpleNamespace(
        scalar=Mock(return_value=None),
        add=added.append,
        commit=Mock(),
        refresh=Mock(),
        rollback=Mock(),
    )
    scheme = severity_router.create_classification_scheme(
        SimpleNamespace(value="IEC", description=None),
        db,
    )
    assert scheme.created_at.tzinfo is None
    assert scheme.updated_at.tzinfo is None

    db.scalar = Mock(side_effect=[None, 0])
    defect = severity_router.create_defect_class(
        SimpleNamespace(
            ai_key="cracked",
            display_label="Cracked",
            default_severity="HIGH",
        ),
        db,
    )
    assert defect.created_at.tzinfo is None
    assert defect.updated_at.tzinfo is None

    inactive = SimpleNamespace(
        id=uuid4(),
        ai_key="cracked",
        display_label="Old",
        default_severity="LOW",
        is_active=False,
    )
    db.scalar = Mock(return_value=inactive)
    reactivated = severity_router.create_defect_class(
        SimpleNamespace(
            ai_key="CRACKED",
            display_label="Cracked",
            default_severity="HIGH",
        ),
        db,
    )
    assert reactivated.updated_at.tzinfo is None

    severity_router.update_defect_class(
        inactive.id,
        SimpleNamespace(display_label="Updated", default_severity="MEDIUM"),
        db,
    )
    assert inactive.updated_at.tzinfo is None
    severity_router.delete_defect_class(inactive.id, db)
    assert inactive.is_active is False
    assert inactive.updated_at.tzinfo is None


def test_severity_repository_delete_updates_utc_timestamp():
    record = SimpleNamespace(is_deleted=False, updated_at=None)
    db = SimpleNamespace(commit=Mock(), rollback=Mock())

    SeverityConfigurationRepository.delete(db, record)

    assert record.is_deleted is True
    assert record.updated_at.tzinfo is None
    db.commit.assert_called_once()


def test_severity_configuration_update_assigns_naive_utc(monkeypatch):
    record = SimpleNamespace(
        id=uuid4(),
        status="INACTIVE",
        name="Config",
        classification_scheme="IEC",
        equipment_category="PV",
        measurement_type="DELTA_T",
        comparison_method="ABSOLUTE",
        unit="C",
        client_id=None,
        updated_at=None,
    )
    monkeypatch.setattr(
        severity_service_module.SeverityConfigurationRepository,
        "get_by_id",
        lambda *_args: record,
    )
    monkeypatch.setattr(
        severity_service_module.SeverityConfigurationRepository,
        "update",
        lambda _db, value: value,
    )
    db = SimpleNamespace(commit=Mock(), refresh=Mock(), rollback=Mock())
    service = SeverityConfigurationService.__new__(SeverityConfigurationService)
    service.db = db
    for method_name in (
        "_validate_classification_scheme",
        "_validate_equipment_category",
        "_validate_client",
        "_validate_unique_name",
    ):
        monkeypatch.setattr(service, method_name, lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        service,
        "_validate_measurement_options",
        lambda measurement, comparison, unit: (measurement, comparison, unit),
    )
    monkeypatch.setattr(
        service, "_severity_to_audit_dict", lambda value: {"name": value.name}
    )
    monkeypatch.setattr(service, "_save_severity_audit_log", lambda **_kwargs: None)
    monkeypatch.setattr(
        severity_service_module,
        "calculate_changes",
        lambda *_args: [],
    )
    monkeypatch.setattr(
        severity_service_module,
        "SeverityConfigurationResponse",
        SimpleNamespace(model_validate=lambda value, **_kwargs: value),
    )

    updated = service.update(
        record.id,
        SimpleNamespace(
            severity_bands=None,
            model_dump=lambda **_kwargs: {},
        ),
    )

    assert updated is record
    assert record.updated_at.tzinfo is None


def test_permission_seeding_preserves_naive_utc_timestamps(monkeypatch):
    from app.core import permissions_catalog

    class QueryStub:
        def filter(self, *_args):
            return self

        def all(self):
            return []

    added = []
    db = SimpleNamespace(
        query=lambda *_args: QueryStub(),
        add=added.append,
        flush=Mock(),
        commit=Mock(),
    )
    result = roles_seed.seed_permissions_catalog(db)

    assert result["created"] == len(roles_seed.ALL_PERMISSIONS)
    assert added
    assert all(item.created_at.tzinfo is None for item in added)
    assert all(item.updated_at.tzinfo is None for item in added)

    monkeypatch.setattr(
        permissions_catalog,
        "ALL_ENDPOINT_PERMISSIONS",
        [("TEST_PERMISSION", "Test permission")],
    )
    added.clear()
    sync_result = roles_seed.sync_endpoint_permissions(db)
    assert sync_result["created"] == 1
    assert added[0].created_at.tzinfo is None
    assert added[0].updated_at.tzinfo is None


def test_current_user_rejects_invalid_jwt_signature(monkeypatch):
    from fastapi.security import HTTPAuthorizationCredentials

    from app.core import dependencies

    monkeypatch.setattr(
        dependencies.settings,
        "JWT_SECRET_KEY",
        "test-only-signing-secret-with-sufficient-length",
    )
    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials="invalid.token.value",
    )
    request = SimpleNamespace(state=SimpleNamespace())

    with pytest.raises(dependencies.AppException) as error:
        dependencies.get_current_user(request, credentials, SimpleNamespace())
    assert error.value.status_code == 401


def test_application_import_registers_fastapi_api_routes():
    import app.main

    assert app.main.app is not None
    assert any(getattr(route, "path", None) == "/docs" for route in app.main.app.routes)


def test_filename_sequence_parser_and_pairing_cover_supported_edges():
    assert _extract_sequence("IR_001.jpg") == ("IR", 1)
    assert _extract_sequence("thermal-frame-42.png") == ("THERMAL_FRAME", 42)
    assert _extract_sequence("...009.JPG") == (None, 9)
    assert _extract_sequence("thermal-final.jpg") == (None, None)
    assert _extract_sequence("A" * 100_000 + "12345.jpg") == (
        "A" * 100_000,
        12345,
    )

    thermal = ImageMetadata(
        file_name="IR_001.jpg",
        image_type=ImageType.FLIR,
        sequence_prefix="IR",
        sequence_number=1,
    )
    optical = ImageMetadata(
        file_name="IR_002.jpg",
        image_type=ImageType.OPTICAL,
        sequence_prefix="IR",
        sequence_number=2,
    )
    unmatched = ImageMetadata(
        file_name="mystery.jpg",
        image_type=ImageType.UNKNOWN,
    )
    result = ImagePairingService().pair_images([optical, unmatched, thermal])

    assert len(result.pairs) == 1
    assert result.pairs[0].matched_by == "filename_sequence"
    assert result.unmatched_files[0].reason == "IMAGE_TYPE_UNKNOWN"
