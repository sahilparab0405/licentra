import uuid
from datetime import date, datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.pagination import CursorPage
from app.modules.identity.schemas import normalize_email

MAX_CREATOR_HANDLES = 25
MAX_NOTES_LENGTH = 500


def _strip_required(raw: str, *, field_name: str) -> str:
    stripped = raw.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be blank.")
    return stripped


def _strip_optional(raw: str | None) -> str | None:
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def _validate_http_url(raw: str | None) -> str | None:
    cleaned = _strip_optional(raw)
    if cleaned is None:
        return None
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("URL must not contain whitespace.")
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL is invalid.") from exc
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must use http:// or https://.")
    if not parsed.hostname:
        raise ValueError("URL must include a valid hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain embedded credentials.")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("URL port must be between 1 and 65535.")
    return cleaned


class ContactInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=40)
    company: str | None = Field(default=None, max_length=160)
    notes: str | None = Field(default=None, max_length=MAX_NOTES_LENGTH)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str | None) -> str | None:
        cleaned = _strip_optional(value)
        if cleaned is None:
            return None
        return normalize_email(cleaned)

    @field_validator("phone", "company", "notes")
    @classmethod
    def strip_text_fields(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    def to_storage_dict(self) -> dict[str, str]:
        return self.model_dump(exclude_none=True)


class CreatorHandle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: str = Field(min_length=1, max_length=40)
    handle: str = Field(min_length=1, max_length=120)
    url: str | None = Field(default=None, max_length=500)

    @field_validator("platform")
    @classmethod
    def validate_platform(cls, value: str) -> str:
        return _strip_required(value, field_name="platform")

    @field_validator("handle")
    @classmethod
    def validate_handle(cls, value: str) -> str:
        return _strip_required(value, field_name="handle")

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        return _validate_http_url(value)

    def to_storage_dict(self) -> dict[str, str]:
        return self.model_dump(exclude_none=True)


class BrandCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    contact: ContactInfo = Field(default_factory=ContactInfo)
    notes: str | None = Field(default=None, max_length=MAX_NOTES_LENGTH)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required(value, field_name="name")

    @field_validator("notes")
    @classmethod
    def validate_notes(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class BrandUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    contact: ContactInfo | None = None
    notes: str | None = Field(default=None, max_length=MAX_NOTES_LENGTH)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value, field_name="name")

    @field_validator("notes")
    @classmethod
    def validate_notes(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @model_validator(mode="after")
    def validate_patch(self) -> "BrandUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name must not be null.")
        if "contact" in self.model_fields_set and self.contact is None:
            raise ValueError("contact must not be null.")
        return self


class BrandResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    contact: ContactInfo
    notes: str | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


class CreatorCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    handles: list[CreatorHandle] = Field(default_factory=list, max_length=MAX_CREATOR_HANDLES)
    contact: ContactInfo = Field(default_factory=ContactInfo)
    notes: str | None = Field(default=None, max_length=MAX_NOTES_LENGTH)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required(value, field_name="name")

    @field_validator("notes")
    @classmethod
    def validate_notes(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class CreatorUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    handles: list[CreatorHandle] | None = Field(default=None, max_length=MAX_CREATOR_HANDLES)
    contact: ContactInfo | None = None
    notes: str | None = Field(default=None, max_length=MAX_NOTES_LENGTH)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value, field_name="name")

    @field_validator("notes")
    @classmethod
    def validate_notes(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @model_validator(mode="after")
    def validate_patch(self) -> "CreatorUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name must not be null.")
        if "handles" in self.model_fields_set and self.handles is None:
            raise ValueError("handles must not be null.")
        if "contact" in self.model_fields_set and self.contact is None:
            raise ValueError("contact must not be null.")
        return self


class CreatorResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    name: str
    handles: list[CreatorHandle]
    contact: ContactInfo
    notes: str | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


class CampaignCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required(value, field_name="name")

    @model_validator(mode="after")
    def validate_dates(self) -> "CampaignCreateRequest":
        if self.start_date is not None and self.end_date is not None:
            if self.end_date < self.start_date:
                raise ValueError("end_date must be on or after start_date.")
        return self


class CampaignUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_id: uuid.UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    start_date: date | None = None
    end_date: date | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value, field_name="name")

    @model_validator(mode="after")
    def validate_patch(self) -> "CampaignUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one field must be provided.")
        if "brand_id" in self.model_fields_set and self.brand_id is None:
            raise ValueError("brand_id must not be null.")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name must not be null.")
        if (
            "start_date" in self.model_fields_set
            and "end_date" in self.model_fields_set
            and self.start_date is not None
            and self.end_date is not None
            and self.end_date < self.start_date
        ):
            raise ValueError("end_date must be on or after start_date.")
        return self


class CampaignResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    brand_id: uuid.UUID
    name: str
    start_date: date | None
    end_date: date | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


class CampaignCreatorResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    campaign_id: uuid.UUID
    creator_id: uuid.UUID
    created_at: datetime
    created_by: uuid.UUID | None


BrandListResponse = CursorPage[BrandResponse]
CreatorListResponse = CursorPage[CreatorResponse]
CampaignListResponse = CursorPage[CampaignResponse]
