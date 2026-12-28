import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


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


class AuthSessionResponse(BaseModel):
    user: AuthUserResponse
    active_org_id: uuid.UUID | None
    expires_at: datetime
    csrf_token: str
