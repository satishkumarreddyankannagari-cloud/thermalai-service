from pydantic import BaseModel, Field


class ClientPublicKey(BaseModel):
    """
    ECDH P-256 public key in JWK format.
    """

    kty: str = Field(..., description="Key type")
    crv: str = Field(..., description="Elliptic curve")
    x: str = Field(..., description="Base64URL encoded X coordinate")
    y: str = Field(..., description="Base64URL encoded Y coordinate")


class HandshakeRequest(BaseModel):
    """
    Request sent by frontend to establish
    an application-level encryption session.
    """

    client_public_key: ClientPublicKey


class HandshakeResponse(BaseModel):
    """
    Response returned by backend.

    None of these values are the AES key.
    """

    session_id: str
    server_public_key: ClientPublicKey
    salt: str

class EncryptedPayload(BaseModel):
    iv: str
    ciphertext: str