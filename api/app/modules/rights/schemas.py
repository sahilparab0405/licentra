"""Strict Pydantic v2 schemas for T16 draft terms, relations, evidence, and checklists."""

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from app.core.pagination import CursorPage
from app.rights_engine.matching import RelationKind
from app.rights_engine.types import Term

TermCategory = Literal[
    "usage",
    "editing",
    "approval",
    "exclusivity",
    "ownership",
    "extension_option",
    "termination",
]
ALL_TERM_CATEGORIES: tuple[TermCategory, ...] = (
    "usage",
    "editing",
    "approval",
    "exclusivity",
    "ownership",
    "extension_option",
    "termination",
)
DraftReviewStatus = Literal["proposed", "confirmed", "edited", "rejected"]
DraftCreateReviewStatus = Literal["proposed"]
CategoryReviewState = Literal["present", "confirmed_absent", "unclear"]
LocationQuality = Literal["exact", "page_only"]

MAX_QUOTE_LENGTH = 600


def _strip_required(value: str, *, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be blank.")
    return stripped


class EvidenceRectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x0: float
    y0: float
    x1: float
    y1: float


class EvidenceRegionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: StrictInt = Field(ge=1)
    rects: list[EvidenceRectInput]


class DraftEvidenceInput(BaseModel):
    """Client evidence input; verification flags are strictly server-owned and forbidden here."""

    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID
    page_no: StrictInt = Field(ge=1)
    block_ids: list[str] = Field(default_factory=list)
    quote: str = Field(min_length=1, max_length=MAX_QUOTE_LENGTH)
    regions: list[EvidenceRegionInput] = Field(default_factory=list)
    geometry_version: str | None = None

    @field_validator("quote")
    @classmethod
    def validate_quote(cls, value: str) -> str:
        return _strip_required(value, field_name="quote")

    @field_validator("geometry_version")
    @classmethod
    def validate_geometry_version(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("geometry_version must not be blank.")
        return stripped


class DraftEvidenceResponse(BaseModel):
    id: uuid.UUID
    draft_term_id: uuid.UUID
    document_id: uuid.UUID
    page_no: int
    block_ids: list[str]
    quote: str
    quote_verified: bool
    regions: list[dict[str, Any]]
    location_quality: LocationQuality
    geometry_version: str | None
    created_at: datetime
    created_by: uuid.UUID | None


class DraftTermCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: uuid.UUID
    term_key: str = Field(min_length=1, max_length=128)
    category: TermCategory
    payload: Term
    review_status: DraftCreateReviewStatus = "proposed"
    evidence: list[DraftEvidenceInput] = Field(default_factory=list)

    @field_validator("term_key")
    @classmethod
    def validate_term_key(cls, value: str) -> str:
        return _strip_required(value, field_name="term_key")


class DraftTermUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_version: StrictInt = Field(ge=1)
    category: TermCategory | None = None
    payload: Term | None = None
    review_status: DraftReviewStatus | None = None
    evidence: list[DraftEvidenceInput] | None = None


class DraftTermResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    document_id: uuid.UUID
    run_id: uuid.UUID | None
    term_key: str
    category: TermCategory
    schema_version: str
    payload: dict[str, Any]
    review_status: DraftReviewStatus
    flags: list[Any]
    reviewed_by: uuid.UUID | None
    row_version: int
    evidence: list[DraftEvidenceResponse]
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


class DraftTermListResponse(BaseModel):
    items: list[DraftTermResponse]


class DraftRelationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_term_key: str = Field(min_length=1, max_length=128)
    to_term_key: str = Field(min_length=1, max_length=128)
    relation: RelationKind
    effective_from: date | None = None

    @field_validator("from_term_key")
    @classmethod
    def validate_from_key(cls, value: str) -> str:
        return _strip_required(value, field_name="from_term_key")

    @field_validator("to_term_key")
    @classmethod
    def validate_to_key(cls, value: str) -> str:
        return _strip_required(value, field_name="to_term_key")


class DraftRelationResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    from_term_key: str
    to_term_key: str
    relation: RelationKind
    effective_from: date | None
    created_at: datetime
    created_by: uuid.UUID | None


class DraftRelationListResponse(BaseModel):
    items: list[DraftRelationResponse]


class CategoryReviewUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: CategoryReviewState
    note: str | None = None

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class CategoryReviewResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    category: TermCategory
    state: CategoryReviewState
    note: str | None
    reviewed_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


class CategoryReviewListResponse(BaseModel):
    items: list[CategoryReviewResponse]


class PublishRightsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    terminated_effective_on: date | None = None
    expected_term_versions: dict[uuid.UUID, Annotated[StrictInt, Field(ge=1)]] | None = None


class TermEvidenceResponse(BaseModel):
    id: uuid.UUID
    term_id: uuid.UUID
    document_id: uuid.UUID
    page_no: int
    block_ids: list[str]
    quote: str
    quote_verified: bool
    regions: list[dict[str, Any]]
    location_quality: LocationQuality
    geometry_version: str | None
    created_at: datetime
    created_by: uuid.UUID | None


class PublishedTermResponse(BaseModel):
    id: uuid.UUID
    rights_version_id: uuid.UUID
    term_key: str
    category: TermCategory
    schema_version: str
    payload: dict[str, Any]
    payload_hash: str
    source_document_id: uuid.UUID
    evidence: list[TermEvidenceResponse]
    created_at: datetime
    created_by: uuid.UUID | None


class TermRelationResponse(BaseModel):
    id: uuid.UUID
    rights_version_id: uuid.UUID
    from_term_id: uuid.UUID
    to_term_id: uuid.UUID
    relation: RelationKind
    effective_from: date | None
    created_at: datetime
    created_by: uuid.UUID | None


class RightsVersionResponse(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    version_no: int
    category_states: dict[TermCategory, CategoryReviewState]
    reviewed_document_ids: list[uuid.UUID]
    terminated_effective_on: date | None
    published_by: uuid.UUID | None
    published_at: datetime
    created_at: datetime
    created_by: uuid.UUID | None
    terms: list[PublishedTermResponse]
    relations: list[TermRelationResponse]


class RightsVersionListResponse(BaseModel):
    items: list[RightsVersionResponse]


class PublishedRightItemResponse(BaseModel):
    id: uuid.UUID
    rights_version_id: uuid.UUID
    agreement_id: uuid.UUID
    version_no: int
    term_key: str
    category: TermCategory
    category_state: CategoryReviewState
    payload: dict[str, Any]
    payload_hash: str
    schema_version: str
    source_document_id: uuid.UUID
    terminated_effective_on: date | None
    published_at: datetime
    evidence: list[TermEvidenceResponse]
    created_at: datetime


PublishedRightsListResponse = CursorPage[PublishedRightItemResponse]
