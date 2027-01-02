"""SQLAlchemy ORM models for T16 draft rights, relations, evidence, and checklists.

All four tables are tenant-scoped with composite tenant-aware foreign keys and
forced PostgreSQL RLS (see migration ``0010_draft_rights_and_checklists``).
All JSONB columns are NOT NULL with explicit ``jsonb_typeof`` checks (no nullable
JSONB where Python ``None`` could serialize to JSON ``'null'``).
``draft_terms.run_id`` is a nullable UUID without an FK until T21 adds ``extraction_runs``.
"""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

_CATEGORIES_SQL = (
    "('usage', 'editing', 'approval', 'exclusivity', "
    "'ownership', 'extension_option', 'termination')"
)
_DRAFT_REVIEW_STATUSES_SQL = "('proposed', 'confirmed', 'edited', 'rejected')"
_RELATION_KINDS_SQL = "('replaces', 'exception_to', 'contradicts')"
_LOCATION_QUALITIES_SQL = "('exact', 'page_only')"
_CATEGORY_STATES_SQL = "('present', 'confirmed_absent', 'unclear')"

_DRAFT_TERM_KEY_CHECK_SQL = "btrim(term_key) <> ''"
_DRAFT_TERM_CATEGORY_CHECK_SQL = f"category IN {_CATEGORIES_SQL}"
_DRAFT_TERM_SCHEMA_VERSION_CHECK_SQL = "btrim(schema_version) <> ''"
_DRAFT_TERM_PAYLOAD_CHECK_SQL = "jsonb_typeof(payload) = 'object'"
_DRAFT_TERM_REVIEW_STATUS_CHECK_SQL = f"review_status IN {_DRAFT_REVIEW_STATUSES_SQL}"
_DRAFT_TERM_FLAGS_CHECK_SQL = "jsonb_typeof(flags) = 'array'"
_DRAFT_TERM_ROW_VERSION_CHECK_SQL = "row_version >= 1"

_DRAFT_REL_FROM_KEY_CHECK_SQL = "btrim(from_term_key) <> ''"
_DRAFT_REL_TO_KEY_CHECK_SQL = "btrim(to_term_key) <> ''"
_DRAFT_REL_NO_SELF_LOOP_CHECK_SQL = "from_term_key <> to_term_key"
_DRAFT_REL_KIND_CHECK_SQL = f"relation IN {_RELATION_KINDS_SQL}"
_DRAFT_REL_EFFECTIVE_FROM_CHECK_SQL = "effective_from IS NULL OR relation = 'replaces'"

_DRAFT_EV_PAGE_NO_CHECK_SQL = "page_no >= 1"
_DRAFT_EV_BLOCK_IDS_CHECK_SQL = "jsonb_typeof(block_ids) = 'array'"
_DRAFT_EV_QUOTE_NON_BLANK_CHECK_SQL = "btrim(quote) <> ''"
_DRAFT_EV_QUOTE_LENGTH_CHECK_SQL = "char_length(quote) <= 600"
_DRAFT_EV_REGIONS_CHECK_SQL = "jsonb_typeof(regions) = 'array'"
_DRAFT_EV_LOCATION_QUALITY_CHECK_SQL = f"location_quality IN {_LOCATION_QUALITIES_SQL}"
_DRAFT_EV_GEOMETRY_VERSION_CHECK_SQL = "geometry_version IS NULL OR btrim(geometry_version) <> ''"

_CAT_REV_CATEGORY_CHECK_SQL = f"category IN {_CATEGORIES_SQL}"
_CAT_REV_STATE_CHECK_SQL = f"state IN {_CATEGORY_STATES_SQL}"

_RV_VERSION_NO_CHECK_SQL = "version_no >= 1"
_RV_CATEGORY_STATES_CHECK_SQL = "jsonb_typeof(category_states) = 'object'"
_RV_REVIEWED_DOC_IDS_CHECK_SQL = "jsonb_typeof(reviewed_document_ids) = 'array'"

_TERM_KEY_CHECK_SQL = "btrim(term_key) <> ''"
_TERM_CATEGORY_CHECK_SQL = f"category IN {_CATEGORIES_SQL}"
_TERM_PAYLOAD_CHECK_SQL = "jsonb_typeof(payload) = 'object'"
_TERM_PAYLOAD_HASH_CHECK_SQL = "payload_hash ~ '^[0-9a-f]{64}$'"
_TERM_SCHEMA_VERSION_CHECK_SQL = "btrim(schema_version) <> ''"

_TERM_REL_NO_SELF_LOOP_CHECK_SQL = "from_term_id <> to_term_id"
_TERM_REL_KIND_CHECK_SQL = f"relation IN {_RELATION_KINDS_SQL}"
_TERM_REL_EFFECTIVE_FROM_CHECK_SQL = "effective_from IS NULL OR relation = 'replaces'"

_TERM_EV_PAGE_NO_CHECK_SQL = "page_no >= 1"
_TERM_EV_BLOCK_IDS_CHECK_SQL = "jsonb_typeof(block_ids) = 'array'"
_TERM_EV_QUOTE_NON_BLANK_CHECK_SQL = "btrim(quote) <> ''"
_TERM_EV_QUOTE_LENGTH_CHECK_SQL = "char_length(quote) <= 600"
_TERM_EV_REGIONS_CHECK_SQL = "jsonb_typeof(regions) = 'array'"
_TERM_EV_LOCATION_QUALITY_CHECK_SQL = f"location_quality IN {_LOCATION_QUALITIES_SQL}"
_TERM_EV_GEOMETRY_VERSION_CHECK_SQL = "geometry_version IS NULL OR btrim(geometry_version) <> ''"
_TERM_EV_EXACT_LOCATION_CHECK_SQL = (
    "location_quality = 'page_only' OR "
    "(quote_verified = true AND jsonb_array_length(regions) > 0 AND geometry_version IS NOT NULL)"
)


class DraftTerm(Base):
    """Tenant-scoped draft term envelope awaiting human review and T17 publication."""

    __tablename__ = "draft_terms"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_draft_terms_org_id"),
        UniqueConstraint(
            "org_id",
            "agreement_id",
            "term_key",
            name="uq_draft_terms_org_agreement_term_key",
        ),
        ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_draft_terms_org_agreement",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_draft_terms_org_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_DRAFT_TERM_KEY_CHECK_SQL, name="ck_draft_terms_term_key_non_blank"),
        CheckConstraint(_DRAFT_TERM_CATEGORY_CHECK_SQL, name="ck_draft_terms_category"),
        CheckConstraint(
            _DRAFT_TERM_SCHEMA_VERSION_CHECK_SQL,
            name="ck_draft_terms_schema_version_non_blank",
        ),
        CheckConstraint(_DRAFT_TERM_PAYLOAD_CHECK_SQL, name="ck_draft_terms_payload_object"),
        CheckConstraint(_DRAFT_TERM_REVIEW_STATUS_CHECK_SQL, name="ck_draft_terms_review_status"),
        CheckConstraint(_DRAFT_TERM_FLAGS_CHECK_SQL, name="ck_draft_terms_flags_array"),
        CheckConstraint(
            _DRAFT_TERM_ROW_VERSION_CHECK_SQL,
            name="ck_draft_terms_row_version_positive",
        ),
        Index("ix_draft_terms_org_agreement_category", "org_id", "agreement_id", "category"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_draft_terms_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    agreement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Nullable UUID without FK until T21 introduces extraction_runs.
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    term_key: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="1.0",
        server_default=sa_text("'1.0'"),
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB(astext_type=Text()), nullable=False)
    review_status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="proposed",
        server_default=sa_text("'proposed'"),
    )
    flags: Mapped[list[Any]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=list,
        server_default=sa_text("'[]'::jsonb"),
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_draft_terms_reviewed_by_users", ondelete="SET NULL"),
        nullable=True,
    )
    row_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=sa_text("1"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_draft_terms_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class DraftRelation(Base):
    """Tenant-scoped draft relation between two draft terms in the same agreement."""

    __tablename__ = "draft_relations"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_draft_relations_org_id"),
        UniqueConstraint(
            "org_id",
            "agreement_id",
            "from_term_key",
            "to_term_key",
            "relation",
            name="uq_draft_relations_org_agreement_endpoints_kind",
        ),
        ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_draft_relations_org_agreement",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "agreement_id", "from_term_key"],
            ["draft_terms.org_id", "draft_terms.agreement_id", "draft_terms.term_key"],
            name="fk_draft_relations_org_agreement_from_term",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "agreement_id", "to_term_key"],
            ["draft_terms.org_id", "draft_terms.agreement_id", "draft_terms.term_key"],
            name="fk_draft_relations_org_agreement_to_term",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            _DRAFT_REL_FROM_KEY_CHECK_SQL,
            name="ck_draft_relations_from_term_key_non_blank",
        ),
        CheckConstraint(
            _DRAFT_REL_TO_KEY_CHECK_SQL,
            name="ck_draft_relations_to_term_key_non_blank",
        ),
        CheckConstraint(_DRAFT_REL_NO_SELF_LOOP_CHECK_SQL, name="ck_draft_relations_no_self_loop"),
        CheckConstraint(_DRAFT_REL_KIND_CHECK_SQL, name="ck_draft_relations_relation"),
        CheckConstraint(
            _DRAFT_REL_EFFECTIVE_FROM_CHECK_SQL,
            name="ck_draft_relations_effective_from_replaces_only",
        ),
        Index("ix_draft_relations_org_agreement", "org_id", "agreement_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_draft_relations_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    agreement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    from_term_key: Mapped[str] = mapped_column(Text, nullable=False)
    to_term_key: Mapped[str] = mapped_column(Text, nullable=False)
    relation: Mapped[str] = mapped_column(Text, nullable=False)
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_draft_relations_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class DraftEvidence(Base):
    """Tenant-scoped quote and canonical highlight geometry attached to a draft term."""

    __tablename__ = "draft_evidence"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_draft_evidence_org_id"),
        ForeignKeyConstraint(
            ["org_id", "draft_term_id"],
            ["draft_terms.org_id", "draft_terms.id"],
            name="fk_draft_evidence_org_draft_term",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_draft_evidence_org_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_DRAFT_EV_PAGE_NO_CHECK_SQL, name="ck_draft_evidence_page_no_positive"),
        CheckConstraint(_DRAFT_EV_BLOCK_IDS_CHECK_SQL, name="ck_draft_evidence_block_ids_array"),
        CheckConstraint(
            _DRAFT_EV_QUOTE_NON_BLANK_CHECK_SQL,
            name="ck_draft_evidence_quote_non_blank",
        ),
        CheckConstraint(_DRAFT_EV_QUOTE_LENGTH_CHECK_SQL, name="ck_draft_evidence_quote_length"),
        CheckConstraint(_DRAFT_EV_REGIONS_CHECK_SQL, name="ck_draft_evidence_regions_array"),
        CheckConstraint(
            _DRAFT_EV_LOCATION_QUALITY_CHECK_SQL,
            name="ck_draft_evidence_location_quality",
        ),
        CheckConstraint(
            _DRAFT_EV_GEOMETRY_VERSION_CHECK_SQL,
            name="ck_draft_evidence_geometry_version_non_blank",
        ),
        Index("ix_draft_evidence_org_draft_term", "org_id", "draft_term_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_draft_evidence_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    draft_term_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)
    block_ids: Mapped[list[str]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=list,
        server_default=sa_text("'[]'::jsonb"),
    )
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    quote_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa_text("false"),
    )
    regions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=list,
        server_default=sa_text("'[]'::jsonb"),
    )
    location_quality: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="page_only",
        server_default=sa_text("'page_only'"),
    )
    geometry_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_draft_evidence_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class CategoryReview(Base):
    """Tenant-scoped mandatory review-checklist answer per agreement and category."""

    __tablename__ = "category_reviews"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_category_reviews_org_id"),
        UniqueConstraint(
            "org_id",
            "agreement_id",
            "category",
            name="uq_category_reviews_org_agreement_category",
        ),
        ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_category_reviews_org_agreement",
            ondelete="CASCADE",
        ),
        CheckConstraint(_CAT_REV_CATEGORY_CHECK_SQL, name="ck_category_reviews_category"),
        CheckConstraint(_CAT_REV_STATE_CHECK_SQL, name="ck_category_reviews_state"),
        Index("ix_category_reviews_org_agreement", "org_id", "agreement_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_category_reviews_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    agreement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_category_reviews_reviewed_by_users", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_category_reviews_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class RightsVersion(Base):
    """Immutable tenant-scoped published rights version snapshot for an agreement."""

    __tablename__ = "rights_versions"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_rights_versions_org_id"),
        UniqueConstraint(
            "org_id",
            "agreement_id",
            "version_no",
            name="uq_rights_versions_org_agreement_version",
        ),
        ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_rights_versions_org_agreement",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_RV_VERSION_NO_CHECK_SQL, name="ck_rights_versions_version_no_positive"),
        CheckConstraint(
            _RV_CATEGORY_STATES_CHECK_SQL,
            name="ck_rights_versions_category_states_object",
        ),
        CheckConstraint(
            _RV_REVIEWED_DOC_IDS_CHECK_SQL,
            name="ck_rights_versions_reviewed_document_ids_array",
        ),
        Index(
            "ix_rights_versions_org_agreement_version",
            "org_id",
            "agreement_id",
            "version_no",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_rights_versions_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    agreement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    category_states: Mapped[dict[str, str]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
    )
    reviewed_document_ids: Mapped[list[str]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=list,
        server_default=sa_text("'[]'::jsonb"),
    )
    terminated_effective_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    published_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_rights_versions_published_by_users", ondelete="SET NULL"),
        nullable=True,
    )
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_rights_versions_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class PublishedTerm(Base):
    """Immutable tenant-scoped effective term row belonging to one rights version."""

    __tablename__ = "terms"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_terms_org_id"),
        UniqueConstraint("org_id", "rights_version_id", "id", name="uq_terms_org_version_id"),
        UniqueConstraint(
            "org_id",
            "rights_version_id",
            "term_key",
            name="uq_terms_org_version_term_key",
        ),
        ForeignKeyConstraint(
            ["org_id", "rights_version_id"],
            ["rights_versions.org_id", "rights_versions.id"],
            name="fk_terms_org_rights_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "source_document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_terms_org_source_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_TERM_KEY_CHECK_SQL, name="ck_terms_term_key_non_blank"),
        CheckConstraint(_TERM_CATEGORY_CHECK_SQL, name="ck_terms_category"),
        CheckConstraint(_TERM_PAYLOAD_CHECK_SQL, name="ck_terms_payload_object"),
        CheckConstraint(_TERM_PAYLOAD_HASH_CHECK_SQL, name="ck_terms_payload_hash_hex"),
        CheckConstraint(_TERM_SCHEMA_VERSION_CHECK_SQL, name="ck_terms_schema_version_non_blank"),
        Index("ix_terms_org_version", "org_id", "rights_version_id"),
        Index("ix_terms_org_category", "org_id", "category"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_terms_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    rights_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    term_key: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB(astext_type=Text()), nullable=False)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)
    schema_version: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="1.0",
        server_default=sa_text("'1.0'"),
    )
    source_document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_terms_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class TermRelation(Base):
    """Immutable relation between two published terms in the same rights version."""

    __tablename__ = "term_relations"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_term_relations_org_id"),
        UniqueConstraint(
            "org_id",
            "rights_version_id",
            "from_term_id",
            "to_term_id",
            "relation",
            name="uq_term_relations_org_version_endpoints_kind",
        ),
        ForeignKeyConstraint(
            ["org_id", "rights_version_id"],
            ["rights_versions.org_id", "rights_versions.id"],
            name="fk_term_relations_org_rights_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "rights_version_id", "from_term_id"],
            ["terms.org_id", "terms.rights_version_id", "terms.id"],
            name="fk_term_relations_org_version_from_term",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "rights_version_id", "to_term_id"],
            ["terms.org_id", "terms.rights_version_id", "terms.id"],
            name="fk_term_relations_org_version_to_term",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_TERM_REL_NO_SELF_LOOP_CHECK_SQL, name="ck_term_relations_no_self_loop"),
        CheckConstraint(_TERM_REL_KIND_CHECK_SQL, name="ck_term_relations_relation"),
        CheckConstraint(
            _TERM_REL_EFFECTIVE_FROM_CHECK_SQL,
            name="ck_term_relations_effective_from_replaces_only",
        ),
        Index("ix_term_relations_org_version", "org_id", "rights_version_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_term_relations_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    rights_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    from_term_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    to_term_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    relation: Mapped[str] = mapped_column(Text, nullable=False)
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_term_relations_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class TermEvidence(Base):
    """Immutable quote and canonical highlight geometry provenance for a published term."""

    __tablename__ = "term_evidence"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_term_evidence_org_id"),
        ForeignKeyConstraint(
            ["org_id", "term_id"],
            ["terms.org_id", "terms.id"],
            name="fk_term_evidence_org_term",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_term_evidence_org_document",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_TERM_EV_PAGE_NO_CHECK_SQL, name="ck_term_evidence_page_no_positive"),
        CheckConstraint(_TERM_EV_BLOCK_IDS_CHECK_SQL, name="ck_term_evidence_block_ids_array"),
        CheckConstraint(
            _TERM_EV_QUOTE_NON_BLANK_CHECK_SQL,
            name="ck_term_evidence_quote_non_blank",
        ),
        CheckConstraint(_TERM_EV_QUOTE_LENGTH_CHECK_SQL, name="ck_term_evidence_quote_length"),
        CheckConstraint(_TERM_EV_REGIONS_CHECK_SQL, name="ck_term_evidence_regions_array"),
        CheckConstraint(
            _TERM_EV_LOCATION_QUALITY_CHECK_SQL,
            name="ck_term_evidence_location_quality",
        ),
        CheckConstraint(
            _TERM_EV_GEOMETRY_VERSION_CHECK_SQL,
            name="ck_term_evidence_geometry_version_non_blank",
        ),
        CheckConstraint(
            _TERM_EV_EXACT_LOCATION_CHECK_SQL,
            name="ck_term_evidence_exact_location_invariants",
        ),
        Index("ix_term_evidence_org_term", "org_id", "term_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_term_evidence_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    term_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)
    block_ids: Mapped[list[str]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=list,
        server_default=sa_text("'[]'::jsonb"),
    )
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    quote_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa_text("false"),
    )
    regions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=list,
        server_default=sa_text("'[]'::jsonb"),
    )
    location_quality: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="page_only",
        server_default=sa_text("'page_only'"),
    )
    geometry_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_term_evidence_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )
