from fastapi import APIRouter, HTTPException, status

from app.modules.crypto.schemas import (
    HandshakeRequest,
    HandshakeResponse,
)
from app.modules.crypto.service import CryptoService
router = APIRouter(
    prefix="/api/crypto",
    tags=["Encryption"],
)


@router.post(
    "/handshake",
    response_model=HandshakeResponse,
    status_code=status.HTTP_200_OK,
)
def create_handshake(
    data: HandshakeRequest,
):

    try:

        return CryptoService.create_handshake(
            client_public_key=data.client_public_key,
        )

    except ValueError as exc:

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    except Exception as exc:

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to establish encryption session",
        ) from exc