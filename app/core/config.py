from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "ThermalAI User Service"

    DB_HOST: str
    DB_PORT: int = 3306
    DB_NAME: str
    DB_USERNAME: str
    DB_PASSWORD: str

    JWT_SECRET_KEY: str = Field(min_length=32)
    JWT_ALGORITHM: Literal["HS256"] = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    # Idle-session policy (ST-017 / AUTH-07), configured only via .env.
    IDLE_SESSION_TIMEOUT_MINUTES: int = 30
    # Show the "session expiring" countdown this long before expiry.
    SESSION_EXPIRY_WARNING_MINUTES: int = 2
    # A rotated refresh token presented again within this window is treated
    # as a concurrent refresh (e.g. two BFF instances), not as theft.
    REFRESH_TOKEN_REUSE_GRACE_SECONDS: int = 30
    COOKIE_SECURE: bool = True

    # Account Lockout time
    ACCOUNT_LOCKOUT_MINUTES: int = 15           # Later will be changed from 1 to 15 min
    MAX_FAILED_LOGIN_ATTEMPTS: int = 5
    FAILED_LOGIN_WINDOW_MINUTES: int = 15

    COMPETENCY_REMINDER_POLL_INTERVAL_SECONDS: int = Field(
        default=3600,
        ge=1,
    )

    EMAIL_ENABLED: bool = False
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = ""
    SMTP_TIMEOUT_SECONDS: int = 30
    SMTP_CA_BUNDLE: str = ""
    EMAIL_POLL_INTERVAL_SECONDS: int = 120
    EMAIL_BATCH_SIZE: int = 50
    EMAIL_MAX_RETRIES: int = Field(default=3, ge=0)

    # MinIO
    MINIO_ENDPOINT: str
    MINIO_ACCESS_KEY: str
    MINIO_SECRET_KEY: str
    MINIO_SECURE: bool = True
    MINIO_BUCKET_NAME: str
    MINIO_DOCUMENT_FOLDER: str = "ticket_attachements"
    MINIO_ASSET_IMPORT_FOLDER: str = "asset_imports"


    # ClamAV malware scanning
    CLAMAV_HOST: str = "127.0.0.1"
    CLAMAV_PORT: int = 3310
    CLAMAV_TIMEOUT: int = 60
    CLAMAV_ENABLED: bool = True
    CLAMAV_QUARANTINE_ENABLED: bool = True
    MINIO_QUARANTINE_FOLDER: str = "quarantined_files"

    # Upload and scanning policy
    MALWARE_SCAN_ENABLED: bool = True
    MALWARE_SCAN_FAILURE_POLICY: str = "closed"
    MALWARE_SCAN_CHUNK_SIZE_BYTES: int = 1024 * 1024
    MAX_UPLOAD_SIZE_MB: int = 25
    # Highest per-category size an Admin may configure. The GUI is hosted on
    # Netlify, whose functions accept ~4.5 MB of binary request body (6 MB
    # Base64-encoded, not configurable), so larger values would never work.
    # Raise this in .env if the GUI moves to hosting without that limit.
    UPLOAD_MAX_ALLOWED_MB: int = Field(default=4, ge=1, le=50)
    MAX_ASSET_PHOTOS: int = 10
    MALWARE_SCAN_API_KEY: str = ""



    # ST-122: Immutable released reports
    MINIO_REPORT_BUCKET_NAME: str = "thermalai-released-reports"

    # Retention period must be set according to your organization's policy.
    MINIO_REPORT_RETENTION_DAYS: int = 2555

    # COMPLIANCE provides stronger immutability than GOVERNANCE.
    MINIO_REPORT_RETENTION_MODE: str = "COMPLIANCE"
    FRONTEND_BASE_URL: str = "https://thermalai-gui.netlify.app"
    INVITATION_EMAIL_ENCRYPTION_KEY: str = ""

    # Exact stored identifiers, verified against configuration data.
    SEVERITY_DELTA_MEASUREMENT_TYPE: str = "DELTA_T"
    SEVERITY_PANEL_MAX_AVG_COMPARISON_METHOD: str= "PANEL_MAX_MINUS_PANEL_AVG"
    SEVERITY_JOINT_COMPARISON_METHOD: str = "JOINT_MAX_MINUS_LEGACY_REFERENCE"

    STANDARD_PROFILE_TIMEZONE: str = "UTC"

    # ST-176: global full-text search (OpenSearch). Off unless enabled in .env;
    # when off, no outbox rows are written and /api/search returns 503.
    SEARCH_ENABLED: bool = False
    OPENSEARCH_URL: str = "http://localhost:9200"
    OPENSEARCH_INDEX: str = "thermalai-search"
    OPENSEARCH_USERNAME: str = ""
    OPENSEARCH_PASSWORD: str = ""
    OPENSEARCH_VERIFY_CERTS: bool = True
    OPENSEARCH_TIMEOUT_SECONDS: float = Field(default=10, gt=0)
    SEARCH_SYNC_INTERVAL_SECONDS: float = Field(default=5, gt=0)
    SEARCH_SYNC_BATCH_SIZE: int = Field(default=200, ge=1, le=1000)
    SEARCH_SYNC_MAX_ATTEMPTS: int = Field(default=5, ge=1)

    @field_validator("JWT_SECRET_KEY")
    @classmethod
    def require_strong_jwt_secret(cls, value: str) -> str:
        if len(value.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET_KEY must contain at least 32 bytes.")
        return value


settings = Settings()


