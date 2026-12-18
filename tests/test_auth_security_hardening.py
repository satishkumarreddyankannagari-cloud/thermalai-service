import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.main as application_module
from app.core.config import Settings
from app.core.exceptions import AppException
from app.core.security import create_access_token, hash_refresh_token
from app.models.base import Base
from app.modules.auth import router as auth_router
from app.modules.auth.models import RefreshToken, UserSession
from app.modules.auth.service import AuthService


def _settings_values(secret: str, algorithm: str = "HS256") -> dict:
    return {
        "DB_HOST": "db.invalid",
        "DB_NAME": "test_only",
        "DB_USERNAME": "test_only",
        "DB_PASSWORD": "test_only",
        "JWT_SECRET_KEY": secret,
        "JWT_ALGORITHM": algorithm,
        "MINIO_ENDPOINT": "storage.invalid:9000",
        "MINIO_ACCESS_KEY": "test_only",
        "MINIO_SECRET_KEY": "test_only",
        "MINIO_BUCKET_NAME": "test_only",
    }


def test_settings_require_hs256_and_a_32_byte_jwt_key():
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(**_settings_values("too-short"))

    with pytest.raises(ValidationError, match="JWT_ALGORITHM"):
        Settings(**_settings_values("a" * 32, "HS512"))

    assert Settings(**_settings_values("a" * 32)).JWT_ALGORITHM == "HS256"


def test_auth_session_token_rejects_unapproved_algorithm_and_expiration(monkeypatch):
    secret = "test-only-signing-secret-with-sufficient-length"
    monkeypatch.setattr(auth_router.settings, "JWT_SECRET_KEY", secret)
    monkeypatch.setattr(auth_router.settings, "JWT_ALGORITHM", "HS256")
    session_id = uuid4()

    wrong_algorithm = jwt.encode(
        {"sid": str(session_id)},
        "x" * 64,
        algorithm="HS512",
    )
    with pytest.raises(AppException) as error:
        auth_router._get_session_id(
            HTTPAuthorizationCredentials(
                scheme="Bearer",
                credentials=wrong_algorithm,
            )
        )
    assert error.value.status_code == 401

    expired = jwt.encode(
        {"sid": str(session_id), "exp": datetime.now(UTC) - timedelta(seconds=1)},
        secret,
        algorithm="HS256",
    )
    with pytest.raises(AppException) as error:
        auth_router._get_session_id(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=expired)
        )
    assert error.value.status_code == 401


def test_access_token_creation_remains_hs256_and_verifies_expiration(monkeypatch):
    secret = "test-only-signing-secret-with-sufficient-length"
    monkeypatch.setattr(auth_router.settings, "JWT_SECRET_KEY", secret)
    monkeypatch.setattr(auth_router.settings, "JWT_ALGORITHM", "HS256")

    token = create_access_token(uuid4(), uuid4())

    claims = jwt.decode(token, secret, algorithms=["HS256"])
    assert claims["user_id"]
    assert claims["sid"]
    assert claims["exp"] > claims["iat"]


def test_refresh_reuse_revokes_only_the_current_session_without_logging_tokens(
    caplog,
):
    assert application_module.app is not None

    raw_token = "RAW-REFRESH-TOKEN-CANARY"
    user_id = uuid4()
    session_id = uuid4()
    now = datetime(2026, 12, 9, 12, 0, 0)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    try:
        with Session(engine, expire_on_commit=False) as db:
            token = RefreshToken(
                id=uuid4(),
                token_hash=hash_refresh_token(raw_token),
                user_id=user_id,
                session_id=session_id,
                expires_at=now + timedelta(days=1),
                created_at=now,
                revoked=False,
                is_revoked=False,
            )
            db.add(token)
            db.commit()
            user_session = UserSession(
                id=session_id,
                user_id=user_id,
                created_at=now,
                last_activity_at=now,
                expires_at=now + timedelta(days=1),
                status="ACTIVE",
                revoked=False,
                revoked_at=None,
            )

            with caplog.at_level(logging.WARNING):
                with pytest.raises(AppException, match="Refresh token reuse"):
                    AuthService._resolve_rotated_token(
                        db, token, raw_token, user_session, now
                    )

            db.refresh(token)
            assert user_session.status == "REVOKED"
            assert user_session.revoked is True
            assert token.revoked is True
            assert token.is_revoked is True
            assert "SECURITY_EVENT=REFRESH_SESSION_REUSE_DETECTED" in caplog.text
            assert str(session_id) in caplog.text
            assert str(user_id) in caplog.text
            assert raw_token not in caplog.text
    finally:
        engine.dispose()
