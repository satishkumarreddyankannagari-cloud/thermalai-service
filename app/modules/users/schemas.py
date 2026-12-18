
from datetime import datetime
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    model_validator,
)

from app.common.utils import to_timezone, validate_timezone

class AccessScopeInput(BaseModel):
    client_id: UUID
    site_id: UUID | None = None

class UserCreate(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=100)
    last_name: str = Field(..., min_length=1, max_length=100)
    email: EmailStr
    country_code: str = Field(
        ...,
        pattern=r"^\+[1-9]\d{0,2}$",
    )
    phone: str = Field(
        ...,
        min_length=10,
        max_length=10,
        pattern=r"^\d{10}$",
    )
    country: str = Field(..., min_length=1, max_length=100)
    state: str | None = Field(default=None, min_length=1, max_length=100)
    city: str = Field(..., min_length=1, max_length=150)
    postal_code: str | None = Field(default=None, max_length=20)
    timezone: str = Field(..., min_length=1, max_length=64)
    role_id: UUID
    client_id: UUID | None = None
    site_id: UUID | None = None
    access_scopes: list["AccessScopeInput"] | None = None
    data_scope_mode: str | None = Field(default=None, pattern="^(ALL|RESTRICTED)$")
    # Only a delegated manager may set a subset; normal ADMIN creation remains unchanged.
    permission_ids: list[UUID] | None = None

    @model_validator(mode="after")
    def validate_user_timezone(self):
        self.timezone = validate_timezone(self.timezone)
        return self


class UserUpdate(BaseModel):
    first_name: str | None = None
    last_name: str | None = None
    email: EmailStr | None = None

    country_code: str | None = Field(
        default=None,
        pattern=r"^\+[1-9]\d{0,2}$",
    )

    phone: str | None = Field(
        default=None,
        min_length=10,
        max_length=10,
        pattern=r"^\d{10}$",
    )

    country: str | None = None
    state: str | None = Field(default=None, min_length=1, max_length=100)
    city: str | None = None
    postal_code: str | None = Field(default=None, max_length=20)
    timezone: str | None = Field(default=None, max_length=64)
    role_id: UUID | None = None
    client_id: UUID | None = None
    site_id: UUID | None = None
    access_scopes: list["AccessScopeInput"] | None = None
    data_scope_mode: str | None = Field(default=None, pattern="^(ALL|RESTRICTED)$")
    # Only a delegated manager may set a subset; normal ADMIN creation remains unchanged.
    permission_ids: list[UUID] | None = None

    @model_validator(mode="after")
    def validate_user_timezone(self):
        if self.timezone is not None:
            self.timezone = validate_timezone(self.timezone)
        return self


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class DeleteUserResponse(BaseModel):
    message: str


class UserMutationResponse(BaseModel):
    id: UUID
    message: str


class UserEntitlementsResponse(BaseModel):
    id: UUID
    name: str
    email: str
    role_id: UUID
    role_name: str | None = None
    client_id: UUID | None = None
    site_id: UUID | None = None
    permissions: list[str]
    data_scope_mode: str = "RESTRICTED"
    created_by: UUID | None = None
    delegated_permissions_enabled: bool = False
    is_root_admin: bool = False
    can_manage_team: bool = False
    login_type: str | None = None
    access_scopes: list[AccessScopeInput] = []


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    first_name: str
    last_name: str
    full_name: str
    email: str
    country_code: str
    phone: str
    country: str
    state: str | None = None
    city: str
    postal_code: str | None = None
    timezone: str

    permissions_count: int = 0
    permission_ids: list[UUID] = []
    role_id: UUID
    role_name: str | None = None
    access_scopes: list[AccessScopeInput] = []
    data_scope_mode: str = "RESTRICTED"
    created_by: UUID | None = None
    delegated_permissions_enabled: bool = False

    client_id: UUID | None
    client_name: str | None = None

    site_id: UUID | None = None
    site_name: str | None = None

    created_at: datetime
    updated_at: datetime | None
    last_login_at: datetime | None

    locked_until: datetime | None = None
    is_locked: bool = False
    is_active: bool
    invitation_accepted: bool = False
    is_deleted: bool
    deleted_at: datetime | None

    # Professional profile approval status (ST-056)
    professional_verification_status: str | None = None

    @model_validator(mode="after")
    def convert_datetime_to_user_timezone(self):
        self.created_at = to_timezone(self.created_at,self.timezone,)
        self.updated_at = to_timezone(self.updated_at,self.timezone,)
        self.last_login_at = to_timezone(self.last_login_at,self.timezone,)
        self.locked_until = to_timezone(self.locked_until,self.timezone,)
        self.deleted_at = to_timezone(self.deleted_at,self.timezone,)
        return self


class UserStatusUpdate(BaseModel):
    is_active: bool

class PaginatedUsersResponse(BaseModel):
    items: list[UserResponse]
    total: int
    page: int
    page_size: int
    total_pages: int

