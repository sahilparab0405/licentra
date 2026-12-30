import uuid
from datetime import date, datetime
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.pagination import CursorPage

MAX_AGREEMENT_TITLE_LENGTH = 240


class AgreementStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    AMENDED = "amended"
    TERMINATED = "terminated"
    EXPIRED = "expired"


class DocumentKind(StrEnum):
    BASE = "base"
    AMENDMENT = "amendment"
    EXTENSION = "extension"


class DocumentProcessingStatus(StrEnum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    READY_FOR_REVIEW = "ready_for_review"
    FAILED = "failed"


def _validate_title(raw: str) -> str:
    stripped = raw.strip()
    if not stripped:
        raise ValueError("title must not be blank.")
    return stripped


def _validate_timezone(raw: str) -> str:
    stripped = raw.strip()
    if not stripped:
        raise ValueError("timezone must not be blank.")
    if stripped == "UTC":
        return "UTC"
    try:
        ZoneInfo(stripped)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise ValueError(f"Unknown or invalid IANA timezone: {stripped!r}.") from exc
    return stripped


class AgreementCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brand_id: uuid.UUID
    creator_id: uuid.UUID
    campaign_id: uuid.UUID | None = None
    title: str = Field(min_length=1, max_length=MAX_AGREEMENT_TITLE_LENGTH)
    signed_on: date | None = None
    timezone: str = Field(default="UTC", min_length=1, max_length=64)
    status: AgreementStatus = AgreementStatus.DRAFT

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _validate_title(value)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        return _validate_timezone(value)


class AgreementResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    brand_id: uuid.UUID
    creator_id: uuid.UUID
    campaign_id: uuid.UUID | None
    title: str
    signed_on: date | None
    timezone: str
    status: AgreementStatus
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


AgreementListResponse = CursorPage[AgreementResponse]


class DocumentResponse(BaseModel):
    """Blueprint-only document metadata; internal storage paths are never exposed."""

    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    kind: DocumentKind
    version_no: int
    sha256: str
    page_count: int
    processing_status: DocumentProcessingStatus
    created_at: datetime
    created_by: uuid.UUID | None
