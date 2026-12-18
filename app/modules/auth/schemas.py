
import re
from email_validator import validate_email, EmailNotValidError
from pydantic import (
    BaseModel,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)


# ---------------------------------------------------------
# Shared password complexity validation
# ---------------------------------------------------------

def validate_password_complexity(password: str) -> str:
    """
    Password policy:
    - Minimum 12 characters
    - At least one uppercase letter
    - At least one lowercase letter
    - At least one digit
    - At least one special character
    """

    errors = []

    if len(password) < 12:
        errors.append("at least 12 characters")

    if not re.search(r"[A-Z]", password):
        errors.append("one uppercase letter")

    if not re.search(r"[a-z]", password):
        errors.append("one lowercase letter")

    if not re.search(r"[0-9]", password):
        errors.append("one digit")

    if not re.search(r"[^A-Za-z0-9]", password):
        errors.append("one special character")

    if errors:
        raise ValueError(
            "Password must contain " + ", ".join(errors) + "."
        )

    return password


# ---------------------------------------------------------
# Login
# ---------------------------------------------------------

class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


# ---------------------------------------------------------
# Change Password
# ---------------------------------------------------------

class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1)

    new_password: str = Field(..., min_length=12)

    confirm_password: str = Field(..., min_length=12)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return validate_password_complexity(value)

    @model_validator(mode="after")
    def validate_passwords(self):
        if self.new_password != self.confirm_password:
            raise ValueError(
                "Password and confirm password do not match."
            )
        return self


# ---------------------------------------------------------
# Accept Invitation
# ---------------------------------------------------------

class AcceptInvitationRequest(BaseModel):
    token: str = Field(..., min_length=20)

    new_password: str = Field(..., min_length=12)

    confirm_password: str = Field(..., min_length=12)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return validate_password_complexity(value)

    @model_validator(mode="after")
    def validate_passwords(self):
        if self.new_password != self.confirm_password:
            raise ValueError(
                "Password and confirm password do not match."
            )
        return self



# ---------------------------------------------------------
# Forgot Password - Request OTP
# ---------------------------------------------------------

class ForgotPasswordRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def validate_email_domain(cls, value: str) -> str:
        try:
            validated = validate_email(
                str(value),
                check_deliverability=True,
            )
            return validated.normalized

        except EmailNotValidError:
            raise ValueError(
                "Please enter a valid email address."
            )



# ---------------------------------------------------------
# Reset Password
# ---------------------------------------------------------
class ResetPasswordRequest(BaseModel):
    reset_token: str = Field(..., min_length=20)

    new_password: str = Field(..., min_length=12)

    confirm_password: str = Field(..., min_length=12)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return validate_password_complexity(value)

    @model_validator(mode="after")
    def validate_passwords(self):
        if self.new_password != self.confirm_password:
            raise ValueError(
                "Password and confirm password do not match."
            )
        return self

class VerifyResetOTPRequest(BaseModel):
    email: EmailStr
    otp: str = Field(
        ...,
        pattern=r"^\d{6}$",
        description="Six-digit password reset OTP"
    )