import base64
import hashlib
import secrets
import string
from datetime import datetime, timedelta, timezone
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.bcrypt import BcryptHasher
from uuid import UUID
from app.core.config import settings

# Explicitly use bcrypt because the existing users table
# contains bcrypt password hashes ($2b$...)
password_hash = PasswordHash((BcryptHasher(),))


def generate_temporary_password(length: int = 12) -> str:
    characters = string.ascii_letters + string.digits
    return "".join(secrets.choice(characters) for _ in range(length))


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(
    plain_password: str,
    hashed_password: str,
) -> bool:
    return password_hash.verify(
        plain_password,
        hashed_password,
    )


# ── Access token ──────────────────────────────────────────────────────────────

def create_access_token(
    user_id: UUID,
    session_id: UUID,
    expires_at: datetime | None = None,
) -> str:

    issued_at = datetime.now(timezone.utc)

    if expires_at is None:
        expire = issued_at + timedelta(
            minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
        )
    else:
        expire = expires_at

        # Database timestamps are stored as naive UTC.
        if expire.tzinfo is None:
            expire = expire.replace(tzinfo=timezone.utc)

    payload = {
        "user_id": str(user_id),
        "sid": str(session_id),
        "iat": issued_at,
        "exp": expire,
    }

    return jwt.encode(
        payload,
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )





# ── Refresh token ─────────────────────────────────────────────────────────────

def generate_refresh_token() -> str:
    """
    Return a cryptographically-random 64-byte (128 hex chars) opaque token.
    This raw value is placed in the HttpOnly cookie; only its SHA-256 hash
    is persisted in the database.
    """
    return secrets.token_hex(64)


def hash_refresh_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of *raw_token* for safe DB storage."""
    return hashlib.sha256(raw_token.encode()).hexdigest()


_SUCCESSOR_KEY_INFO = b"thermalai/refresh-token-successor/v1"


def _successor_key(predecessor_raw_token: str) -> bytes:
    """
    Derive the key that seals a successor token from the predecessor token.

    HKDF with a dedicated label keeps this key unrelated to the stored
    SHA-256 token hash, so database contents alone cannot unseal anything.
    """
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_SUCCESSOR_KEY_INFO,
    ).derive(predecessor_raw_token.encode())


def seal_successor_token(predecessor_raw_token: str, successor_raw_token: str) -> str:
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(_successor_key(predecessor_raw_token)).encrypt(
        nonce, successor_raw_token.encode(), None
    )
    return base64.urlsafe_b64encode(nonce + ciphertext).decode()


def unseal_successor_token(predecessor_raw_token: str, sealed: str) -> str | None:
    """Return the successor raw token, or None if it cannot be unsealed."""
    try:
        blob = base64.urlsafe_b64decode(sealed.encode())
        plaintext = AESGCM(_successor_key(predecessor_raw_token)).decrypt(
            blob[:12], blob[12:], None
        )
        return plaintext.decode()
    except (InvalidTag, ValueError):
        return None


def refresh_token_expiry() -> datetime:
    """Absolute naive UTC expiry for a newly-issued refresh token (MySQL-safe)."""
    from app.common.utils import utc_now
    from datetime import timedelta
    return utc_now() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

def generate_invitation_token() -> str:
    """
    Generate a cryptographically secure invitation token.
    """
    return secrets.token_urlsafe(48)


def hash_invitation_token(token: str) -> str:
    """
    Store only the SHA-256 hash of the invitation token.
    """
    return hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()