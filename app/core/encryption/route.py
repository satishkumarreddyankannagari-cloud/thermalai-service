import json

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.modules.crypto.schemas import EncryptedPayload
from app.modules.crypto.service import (
    CryptoService,
    get_encryption_session,
)


class EncryptionRoute(APIRoute):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.requires_encryption = getattr(
            self.endpoint,
            "requires_encryption",
            False,
        )

    def get_route_handler(self):
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(
            request: Request,
        ) -> Response:

            # ==================================================
            # UNENCRYPTED ENDPOINT
            # ==================================================

            if not self.requires_encryption:
                return await original_route_handler(request)

            # ==================================================
            # 1. GET ENCRYPTION SESSION
            # ==================================================

            encryption_session_id = request.headers.get(
                "X-Encryption-Session"
            )

            if not encryption_session_id:
                return JSONResponse(
                    status_code=401,
                    content={
                        "success": False,
                        "message": (
                            "X-Encryption-Session header is required"
                        ),
                    },
                )

            encryption_session = get_encryption_session(
                encryption_session_id
            )

            # ==================================================
            # 2. DECRYPT REQUEST BODY
            #
            # GET / HEAD normally don't have a request body.
            # For these methods we directly execute the endpoint.
            # ==================================================

            if request.method not in {"GET", "HEAD"}:

                encrypted_body = await request.body()

                if not encrypted_body:
                    return JSONResponse(
                        status_code=400,
                        content={
                            "success": False,
                            "message": "Request body is required",
                        },
                    )

                # ----------------------------------------------
                # Parse encrypted payload
                # ----------------------------------------------

                try:
                    encrypted_payload = (
                        EncryptedPayload.model_validate(
                            json.loads(
                                encrypted_body
                            )
                        )
                    )
                except Exception:
                    return JSONResponse(
                        status_code=400,
                        content={
                            "success": False,
                            "message": (
                                "Invalid encrypted payload"
                            ),
                        },
                    )

                # ----------------------------------------------
                # Decrypt request
                # ----------------------------------------------

                try:
                    decrypted_data = (
                        CryptoService.decrypt_payload(
                            aes_key=(
                                encryption_session.aes_key
                            ),
                            iv=encrypted_payload.iv,
                            ciphertext=(
                                encrypted_payload.ciphertext
                            ),
                        )
                    )

                except Exception:
                    return JSONResponse(
                        status_code=400,
                        content={
                            "success": False,
                            "message": (
                                "Unable to decrypt request"
                            ),
                        },
                    )

                # ----------------------------------------------
                # Replace request body
                # ----------------------------------------------

                decrypted_body = json.dumps(
                    decrypted_data
                ).encode("utf-8")

                async def receive():
                    return {
                        "type": "http.request",
                        "body": decrypted_body,
                        "more_body": False,
                    }

                request = Request(
                    request.scope,
                    receive,
                )

            # ==================================================
            # 3. EXECUTE EXISTING ENDPOINT
            # ==================================================

            response = await original_route_handler(
                request
            )

            # ==================================================
            # 4. DON'T ENCRYPT EMPTY RESPONSE
            # ==================================================

            if (
                response.body is None
                or not response.body
            ):
                return response

            # ==================================================
            # 5. PARSE RESPONSE JSON
            # ==================================================

            try:
                response_data = json.loads(
                    response.body.decode("utf-8")
                )
            except Exception:
                # Don't try to encrypt non-JSON responses
                return response

            # ==================================================
            # 6. ENCRYPT RESPONSE
            # ==================================================

            encrypted_response = (
                CryptoService.encrypt_payload(
                    aes_key=encryption_session.aes_key,
                    payload=response_data,
                )
            )

            # ==================================================
            # 7. RETURN ENCRYPTED RESPONSE
            # ==================================================

            return JSONResponse(
                status_code=response.status_code,
                content=encrypted_response,
                headers={
                    key: value
                    for key, value in response.headers.items()
                    if key.lower()
                    not in {
                        "content-length",
                        "content-type",
                    }
                },
            )

        return custom_route_handler