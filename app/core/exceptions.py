from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError


class AppException(Exception):
    def __init__(
        self,
        message: str,
        status_code: int = 400,
    ):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class UserNotFoundException(AppException):
    def __init__(self):
        super().__init__(
            message="User not found.",
            status_code=404,
        )


class DuplicateUserException(AppException):
    def __init__(self, detail: str):
        super().__init__(
            message=detail,
            status_code=409,
        )


async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
):
    trace_id = getattr(request.state, "trace_id", None)
    errors = []
    for error in exc.errors():
        location = error.get("loc", ())
        field = ".".join(
            str(item)
            for item in location
            if item not in ("body", "query")
        )
        raw_msg: str = error.get("msg", "Validation error")
        # Pydantic v2 prefixes model_validator errors with "Value error, "
        clean_msg = raw_msg.removeprefix("Value error, ").strip()
        if error["type"] == "missing":
            label = field if field else "A required field"
            errors.append(f"{label} is required")
        elif field:
            errors.append(f"{field}: {clean_msg}")
        else:
            errors.append(clean_msg)
    return JSONResponse(
        status_code=422,
        content={
            "success": False,
            "message": "; ".join(errors) if errors else "Validation failed.",
            "trace_id": trace_id,
        },
    )


class RoleNotFoundException(AppException):
    def __init__(self, message: str = "Selected role does not exist."):
        super().__init__(
            message=message,
            status_code=404,
        )


class DuplicateRoleException(AppException):
    def __init__(self, message: str = "Role already exists"):
        super().__init__(
            message=message,
            status_code=409,
        )


class InvalidRoleNameException(AppException):
    def __init__(
        self,
        message: str = (
            "Role name must contain only alphabetic characters, "
            "spaces, and underscores"
        ),
    ):
        super().__init__(
            message=message,
            status_code=422,
        )


class ClientNotFoundException(AppException):
    def __init__(self, message: str = "Selected client does not exist."):
        super().__init__(
            message=message,
            status_code=404,
        )


class DuplicateClientException(AppException):
    def __init__(self, message: str = "Client already exists."):
        super().__init__(
            message=message,
            status_code=409,
        )


class ContractNotFoundException(AppException):
    def __init__(
        self,
        message: str = "Contract not found.",
    ):
        super().__init__(
            message=message,
            status_code=404,
        )


class DuplicateContractException(AppException):
    def __init__(
        self,
        message: str = "Contract already exists.",
    ):
        super().__init__(
            message=message,
            status_code=409,
        )


class SLANotFoundException(AppException):
    def __init__(
        self,
        message: str = "SLA not found.",
    ):
        super().__init__(
            message=message,
            status_code=404,
        )


class SiteNotFoundException(AppException):
    def __init__(self, message: str = "Site not found."):
        super().__init__(
            message=message,
            status_code=404,
        )


class DuplicateSiteException(AppException):
    def __init__(self, message: str = "Site already exists."):
        super().__init__(
            message=message,
            status_code=409,
        )


class AssetNotFoundException(AppException):
    def __init__(self, message: str = "Asset not found."):
        super().__init__(
            message=message,
            status_code=404,
        )


class DuplicateAssetException(AppException):
    def __init__(self, message: str = "Asset already exists."):
        super().__init__(
            message=message,
            status_code=409,
        )


class InvalidCredentialsException(AppException):
    def __init__(self):
        super().__init__(
            message="Current password is incorrect.",
            status_code=401,
        )


class UnauthorizedException(AppException):
    def __init__(self):
        super().__init__(
            message="You do not have permission to perform this operation.",
            status_code=403,
        )


class AccountLockedException(AppException):
    def __init__(self, unlock_at: str):
        super().__init__(
            message=(
                "Your account has been locked due to multiple failed login "
                f"attempts. Please try again after {unlock_at}, or reset your "
                "password to unlock it now."
            ),
            status_code=403,
        )


class AdminRoleAssignmentException(AppException):
    def __init__(self):
        super().__init__(
            message="Users cannot be created or assigned the ADMIN role.",
            status_code=403,
        )


async def app_exception_handler(
    request: Request,
    exc: AppException,
):
    trace_id = getattr(request.state, "trace_id", None)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "message": exc.message,
            "trace_id": trace_id,
        },
    )


async def general_exception_handler(
    request: Request,
    exc: Exception,
):
    trace_id = getattr(request.state, "trace_id", None)
    return JSONResponse(
        status_code=500,
        content={
            "success": False,
            "message": "Internal server error",
            "trace_id": trace_id,
        },
    )


class MalwareDetectedException(AppException):
    def __init__(self, file_name: str, threat_name: str):
        self.threat_name = threat_name
        super().__init__(
            message=(
                f"Security alert: The uploaded file '{file_name}' was identified as "
                f"malicious ({threat_name}) and has been rejected."
            ),
            status_code=400,
        )


class MalwareScanServiceUnavailableException(AppException):
    def __init__(self):
        super().__init__(
            message=(
                "File upload blocked: The security malware scanning service is temporarily "
                "unavailable. Please contact the system administrator."
            ),
            status_code=503,
        )
