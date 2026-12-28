import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.identity.permissions import Action, Role


def normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if not email or len(email) > 254 or any(ch.isspace() for ch in email):
        raise ValueError("Invalid email address.")
    local, sep, domain = email.partition("@")
    if sep != "@" or not local or not domain or "@" in domain:
        raise ValueError("Invalid email address.")
    if "." not in domain or domain.startswith(".") or domain.endswith("."):
        raise ValueError("Invalid email address.")
    return email


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Display name must not be blank.")
        return stripped


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return normalize_email(value)


class AuthUserResponse(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str


class OrgSummaryResponse(BaseModel):
    id: uuid.UUID
    name: str
    timezone: str
    is_demo: bool
    expires_at: datetime | None = None


class MembershipSummaryResponse(BaseModel):
    org: OrgSummaryResponse
    role: Role


class AuthSessionResponse(BaseModel):
    user: AuthUserResponse
    active_org_id: uuid.UUID | None
    expires_at: datetime
    csrf_token: str
    active_org: OrgSummaryResponse | None = None
    active_role: Role | None = None
    capabilities: list[Action] = Field(default_factory=list)
    memberships: list[MembershipSummaryResponse] = Field(default_factory=list)


class SwitchOrgRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    org_id: uuid.UUID


class MemberResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    email: str
    display_name: str
    role: Role
    created_at: datetime


class AddMemberRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    role: Role

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return normalize_email(value)


class UpdateMemberRoleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


class CreateInviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role


class InviteCreatedResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    role: Role
    token: str
    expires_at: datetime


class AcceptInviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=16, max_length=256)

    @field_validator("token")
    @classmethod
    def validate_token(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 16 or any(ch.isspace() for ch in stripped):
            raise ValueError("Invalid invite token.")
        return stripped
