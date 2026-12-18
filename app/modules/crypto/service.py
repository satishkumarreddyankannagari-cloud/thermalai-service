import base64
import secrets
import os
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from app.modules.crypto.schemas import (
    ClientPublicKey,
    HandshakeResponse,
)
from app.modules.crypto.session_store import (
    encryption_session_store,
)
from fastapi import HTTPException, status
from app.modules.crypto.session_store import (
        EncryptionSession,
        encryption_session_store,
)
import json
def get_encryption_session(
        session_id: str,
    ) -> EncryptionSession:

        session = encryption_session_store.get(
            session_id
        )

        if session is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired encryption session",
            )

        return session

HKDF_INFO = b"thermal-ai-api-encryption-v1"

HKDF_KEY_LENGTH = 32

SALT_LENGTH = 32

SESSION_TTL_MINUTES = 30


def _base64url_decode(value: str) -> bytes:
    """
    Decode Base64URL without requiring '=' padding.
    """

    padding = "=" * (-len(value) % 4)

    return base64.urlsafe_b64decode(
        value + padding
    )


def _base64url_encode(value: bytes) -> str:
    """
    Encode bytes as Base64URL without '=' padding.
    """

    return base64.urlsafe_b64encode(
        value
    ).decode("ascii").rstrip("=")


class CryptoService:

    @staticmethod
    def _import_client_public_key(
        client_public_key: ClientPublicKey,
    ) -> ec.EllipticCurvePublicKey:

        if client_public_key.kty != "EC":
            raise ValueError("Unsupported key type")

        if client_public_key.crv != "P-256":
            raise ValueError("Unsupported elliptic curve")

        try:
            x_bytes = _base64url_decode(
                client_public_key.x
            )

            y_bytes = _base64url_decode(
                client_public_key.y
            )

            x = int.from_bytes(
                x_bytes,
                byteorder="big",
            )

            y = int.from_bytes(
                y_bytes,
                byteorder="big",
            )

        except Exception as exc:
            raise ValueError(
                "Invalid client public key"
            ) from exc

        public_numbers = ec.EllipticCurvePublicNumbers(
            x=x,
            y=y,
            curve=ec.SECP256R1(),
        )

        return public_numbers.public_key()

    @staticmethod
    def _export_public_key(
        public_key: ec.EllipticCurvePublicKey,
    ) -> ClientPublicKey:

        public_numbers = public_key.public_numbers()

        x_bytes = public_numbers.x.to_bytes(
            32,
            byteorder="big",
        )

        y_bytes = public_numbers.y.to_bytes(
            32,
            byteorder="big",
        )

        return ClientPublicKey(
            kty="EC",
            crv="P-256",
            x=_base64url_encode(x_bytes),
            y=_base64url_encode(y_bytes),
        )

    @staticmethod
    def create_handshake(
        client_public_key: ClientPublicKey,
    ) -> HandshakeResponse:

        # --------------------------------------------------
        # 1. Convert frontend JWK -> Python EC public key
        # --------------------------------------------------

        client_public_key_obj = (
            CryptoService._import_client_public_key(
                client_public_key
            )
        )

        # --------------------------------------------------
        # 2. Generate temporary backend ECDH key pair
        # --------------------------------------------------

        server_private_key = ec.generate_private_key(
            # P-256 must match the frontend handshake curve; accepted until both sides move to P-384.
            ec.SECP256R1()  # nosemgrep: python.cryptography.security.insufficient-ec-key-size.insufficient-ec-key-size
        )

        server_public_key = (
            server_private_key.public_key()
        )

        # --------------------------------------------------
        # 3. Calculate ECDH shared secret
        # --------------------------------------------------

        shared_secret = (
            server_private_key.exchange(
                ec.ECDH(),
                client_public_key_obj,
            )
        )

        # --------------------------------------------------
        # 4. Generate random HKDF salt
        # --------------------------------------------------

        salt = secrets.token_bytes(
            SALT_LENGTH
        )

        # --------------------------------------------------
        # 5. Derive AES-256 key using HKDF-SHA256
        # --------------------------------------------------

        aes_key = HKDF(
            algorithm=hashes.SHA256(),
            length=HKDF_KEY_LENGTH,
            salt=salt,
            info=HKDF_INFO,
        ).derive(shared_secret)

        # --------------------------------------------------
        # 6. Generate opaque session ID
        # --------------------------------------------------

        session_id = secrets.token_urlsafe(32)

        # --------------------------------------------------
        # 7. Store derived AES key
        # --------------------------------------------------

        encryption_session_store.create(
            session_id=session_id,
            aes_key=aes_key,
            ttl_minutes=SESSION_TTL_MINUTES,
        )

        # --------------------------------------------------
        # 8. Return ONLY public information
        # --------------------------------------------------

        return HandshakeResponse(
            session_id=session_id,
            server_public_key=(
                CryptoService._export_public_key(
                    server_public_key
                )
            ),
            salt=_base64url_encode(salt),
        )
    @staticmethod
    def encrypt_payload(
        aes_key: bytes,
        payload: dict,
    ) -> dict:

        iv = os.urandom(12)

        plaintext = json.dumps(
            payload
        ).encode("utf-8")

        aesgcm = AESGCM(aes_key)

        ciphertext = aesgcm.encrypt(
            iv,
            plaintext,
            None,
        )

        return {
            "iv": base64.b64encode(iv).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }

    def decrypt_payload(
        aes_key: bytes,
        iv: str,
        ciphertext: str,
    ) -> dict:

        iv_bytes = base64.b64decode(iv)
        ciphertext_bytes = base64.b64decode(ciphertext)

        aesgcm = AESGCM(aes_key)

        plaintext = aesgcm.decrypt(
            iv_bytes,
            ciphertext_bytes,
            None,
        )

        return json.loads(
            plaintext.decode("utf-8")
        )


   