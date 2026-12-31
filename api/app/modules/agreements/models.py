import uuid
from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Double,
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

_AGREEMENT_STATUS_CHECK_SQL = "status IN ('draft', 'active', 'amended', 'terminated', 'expired')"
_DOCUMENT_KIND_CHECK_SQL = "kind IN ('base', 'amendment', 'extension')"
_DOCUMENT_VERSION_CHECK_SQL = "version_no >= 1"
_DOCUMENT_SHA256_CHECK_SQL = "sha256 ~ '^[0-9a-f]{64}$'"
_DOCUMENT_PAGE_COUNT_CHECK_SQL = "page_count >= 1"
_DOCUMENT_STATUS_CHECK_SQL = (
    "processing_status IN ('uploaded', 'processing', 'ready_for_review', 'failed')"
)
_DOCUMENT_STORAGE_KEY_CHECK_SQL = "btrim(storage_key) <> ''"

_PAGE_NO_CHECK_SQL = "page_no >= 1"
_PAGE_WIDTH_PT_CHECK_SQL = "width_pt > 0"
_PAGE_HEIGHT_PT_CHECK_SQL = "height_pt > 0"
_PAGE_ROTATION_CHECK_SQL = "rotation IN (0, 90, 180, 270)"
_PAGE_CROP_BOX_CHECK_SQL = "jsonb_typeof(crop_box) = 'object'"
_PAGE_TEXT_SOURCE_CHECK_SQL = "text_source IN ('pdf_text', 'needs_manual')"
_PAGE_GEOMETRY_VERSION_CHECK_SQL = "btrim(geometry_version) <> ''"

_BLOCK_PAGE_NO_CHECK_SQL = "page_no >= 1"
_BLOCK_ORDINAL_CHECK_SQL = "ordinal >= 1"
_BLOCK_KEY_FORMAT_CHECK_SQL = (
    "block_key = ('p' || page_no::text || '-b' || "
    "CASE WHEN ordinal < 10 THEN '0' || ordinal::text ELSE ordinal::text END)"
)
_BLOCK_WORDS_CHECK_SQL = "jsonb_typeof(words) = 'array'"
_BLOCK_BBOX_CHECK_SQL = "bbox IS NULL OR jsonb_typeof(bbox) = 'object'"


class Agreement(Base):
    """Tenant-scoped agreement metadata record with same-org composite foreign keys."""

    __tablename__ = "agreements"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_agreements_org_id"),
        ForeignKeyConstraint(
            ["org_id", "brand_id"],
            ["brands.org_id", "brands.id"],
            name="fk_agreements_org_brand",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "creator_id"],
            ["creators.org_id", "creators.id"],
            name="fk_agreements_org_creator",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["org_id", "campaign_id"],
            ["campaigns.org_id", "campaigns.id"],
            name="fk_agreements_org_campaign",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_AGREEMENT_STATUS_CHECK_SQL, name="ck_agreements_status"),
        Index("ix_agreements_org_brand", "org_id", "brand_id"),
        Index("ix_agreements_org_creator", "org_id", "creator_id"),
        Index("ix_agreements_org_campaign", "org_id", "campaign_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_agreements_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    signed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    timezone: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="UTC",
        server_default=sa_text("'UTC'"),
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="draft",
        server_default=sa_text("'draft'"),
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
        ForeignKey("users.id", name="fk_agreements_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


Index(
    "ix_agreements_org_created_id",
    Agreement.org_id,
    Agreement.created_at.desc(),
    Agreement.id.desc(),
)


class Document(Base):
    """Tenant-scoped uploaded PDF agreement document record."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_documents_org_id"),
        UniqueConstraint(
            "org_id",
            "agreement_id",
            "version_no",
            name="uq_documents_org_agreement_version",
        ),
        UniqueConstraint(
            "org_id",
            "agreement_id",
            "sha256",
            name="uq_documents_org_agreement_sha256",
        ),
        ForeignKeyConstraint(
            ["org_id", "agreement_id"],
            ["agreements.org_id", "agreements.id"],
            name="fk_documents_org_agreement",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_DOCUMENT_KIND_CHECK_SQL, name="ck_documents_kind"),
        CheckConstraint(_DOCUMENT_VERSION_CHECK_SQL, name="ck_documents_version_no_positive"),
        CheckConstraint(_DOCUMENT_SHA256_CHECK_SQL, name="ck_documents_sha256_hex"),
        CheckConstraint(_DOCUMENT_PAGE_COUNT_CHECK_SQL, name="ck_documents_page_count_positive"),
        CheckConstraint(_DOCUMENT_STATUS_CHECK_SQL, name="ck_documents_processing_status"),
        CheckConstraint(_DOCUMENT_STORAGE_KEY_CHECK_SQL, name="ck_documents_storage_key_non_blank"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_documents_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    agreement_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)
    processing_status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="uploaded",
        server_default=sa_text("'uploaded'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_documents_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


Index(
    "ix_documents_org_agreement_version",
    Document.org_id,
    Document.agreement_id,
    Document.version_no.desc(),
)


class DocumentPage(Base):
    """Tenant-scoped physical PDF page geometry and text-source metadata."""

    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_document_pages_org_id"),
        UniqueConstraint(
            "org_id",
            "document_id",
            "page_no",
            name="uq_document_pages_org_document_page",
        ),
        ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_document_pages_org_document",
            ondelete="CASCADE",
        ),
        CheckConstraint(_PAGE_NO_CHECK_SQL, name="ck_document_pages_page_no_positive"),
        CheckConstraint(_PAGE_WIDTH_PT_CHECK_SQL, name="ck_document_pages_width_pt_positive"),
        CheckConstraint(_PAGE_HEIGHT_PT_CHECK_SQL, name="ck_document_pages_height_pt_positive"),
        CheckConstraint(_PAGE_ROTATION_CHECK_SQL, name="ck_document_pages_rotation"),
        CheckConstraint(_PAGE_CROP_BOX_CHECK_SQL, name="ck_document_pages_crop_box_object"),
        CheckConstraint(_PAGE_TEXT_SOURCE_CHECK_SQL, name="ck_document_pages_text_source"),
        CheckConstraint(
            _PAGE_GEOMETRY_VERSION_CHECK_SQL,
            name="ck_document_pages_geometry_version_non_blank",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_document_pages_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)
    width_pt: Mapped[float] = mapped_column(Double, nullable=False)
    height_pt: Mapped[float] = mapped_column(Double, nullable=False)
    rotation: Mapped[int] = mapped_column(Integer, nullable=False)
    crop_box: Mapped[dict[str, float]] = mapped_column(JSONB(astext_type=Text()), nullable=False)
    text_source: Mapped[str] = mapped_column(Text, nullable=False)
    geometry_version: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="1.0",
        server_default=sa_text("'1.0'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_document_pages_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


class TextBlock(Base):
    """Tenant-scoped segmented text block with canonical normalized coordinates.

    Full-text ``tsv`` column is deferred to M9.
    """

    __tablename__ = "text_blocks"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_text_blocks_org_id"),
        UniqueConstraint(
            "org_id",
            "document_id",
            "block_key",
            name="uq_text_blocks_org_document_block_key",
        ),
        UniqueConstraint(
            "org_id",
            "document_id",
            "page_no",
            "ordinal",
            name="uq_text_blocks_org_document_page_ordinal",
        ),
        ForeignKeyConstraint(
            ["org_id", "document_id"],
            ["documents.org_id", "documents.id"],
            name="fk_text_blocks_org_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["org_id", "document_id", "page_no"],
            [
                "document_pages.org_id",
                "document_pages.document_id",
                "document_pages.page_no",
            ],
            name="fk_text_blocks_org_document_page",
            ondelete="CASCADE",
        ),
        CheckConstraint(_BLOCK_PAGE_NO_CHECK_SQL, name="ck_text_blocks_page_no_positive"),
        CheckConstraint(_BLOCK_ORDINAL_CHECK_SQL, name="ck_text_blocks_ordinal_positive"),
        CheckConstraint(_BLOCK_KEY_FORMAT_CHECK_SQL, name="ck_text_blocks_block_key_format"),
        CheckConstraint(_BLOCK_WORDS_CHECK_SQL, name="ck_text_blocks_words_array"),
        CheckConstraint(_BLOCK_BBOX_CHECK_SQL, name="ck_text_blocks_bbox_object"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_text_blocks_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    block_key: Mapped[str] = mapped_column(Text, nullable=False)
    section_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    words: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=list,
        server_default=sa_text("'[]'::jsonb"),
    )
    bbox: Mapped[dict[str, float] | None] = mapped_column(
        JSONB(astext_type=Text(), none_as_null=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_text_blocks_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )
