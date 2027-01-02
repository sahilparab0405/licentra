import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Connection, delete, func, insert, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.pagination import DEFAULT_PAGE_LIMIT, Cursor, keyset_desc_filter
from app.modules.agreements.models import Agreement, Document, DocumentPage, TextBlock


@dataclass(frozen=True, slots=True)
class AgreementRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    brand_id: uuid.UUID
    creator_id: uuid.UUID
    campaign_id: uuid.UUID | None
    title: str
    signed_on: date | None
    timezone: str
    status: str
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


def _agreement_from_row(row: Any) -> AgreementRecord:
    return AgreementRecord(
        id=row[0],
        org_id=row[1],
        brand_id=row[2],
        creator_id=row[3],
        campaign_id=row[4],
        title=str(row[5]),
        signed_on=row[6],
        timezone=str(row[7]),
        status=str(row[8]),
        created_at=row[9],
        updated_at=row[10],
        created_by=row[11],
    )


def insert_agreement(
    conn: Connection,
    *,
    agreement_id: uuid.UUID,
    org_id: uuid.UUID,
    brand_id: uuid.UUID,
    creator_id: uuid.UUID,
    campaign_id: uuid.UUID | None,
    title: str,
    signed_on: date | None,
    timezone: str,
    status: str,
    created_by: uuid.UUID | None,
) -> AgreementRecord:
    """Insert one agreement record on the caller's open connection."""
    stmt = (
        insert(Agreement)
        .values(
            id=agreement_id,
            org_id=org_id,
            brand_id=brand_id,
            creator_id=creator_id,
            campaign_id=campaign_id,
            title=title,
            signed_on=signed_on,
            timezone=timezone,
            status=status,
            created_by=created_by,
        )
        .returning(
            Agreement.id,
            Agreement.org_id,
            Agreement.brand_id,
            Agreement.creator_id,
            Agreement.campaign_id,
            Agreement.title,
            Agreement.signed_on,
            Agreement.timezone,
            Agreement.status,
            Agreement.created_at,
            Agreement.updated_at,
            Agreement.created_by,
        )
    )
    return _agreement_from_row(conn.execute(stmt).one())


def get_agreement_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> AgreementRecord | None:
    """Fetch one agreement record explicitly scoped to ``org_id``."""
    stmt = select(
        Agreement.id,
        Agreement.org_id,
        Agreement.brand_id,
        Agreement.creator_id,
        Agreement.campaign_id,
        Agreement.title,
        Agreement.signed_on,
        Agreement.timezone,
        Agreement.status,
        Agreement.created_at,
        Agreement.updated_at,
        Agreement.created_by,
    ).where(Agreement.org_id == org_id, Agreement.id == agreement_id)
    row = conn.execute(stmt).one_or_none()
    return _agreement_from_row(row) if row is not None else None


def list_agreements(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    cursor: Cursor | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> list[AgreementRecord]:
    """List up to ``limit + 1`` agreements strictly scoped to ``org_id``."""
    stmt = select(
        Agreement.id,
        Agreement.org_id,
        Agreement.brand_id,
        Agreement.creator_id,
        Agreement.campaign_id,
        Agreement.title,
        Agreement.signed_on,
        Agreement.timezone,
        Agreement.status,
        Agreement.created_at,
        Agreement.updated_at,
        Agreement.created_by,
    ).where(Agreement.org_id == org_id)
    if cursor is not None:
        stmt = stmt.where(keyset_desc_filter(Agreement.created_at, Agreement.id, cursor))
    stmt = stmt.order_by(Agreement.created_at.desc(), Agreement.id.desc()).limit(limit + 1)
    return [_agreement_from_row(row) for row in conn.execute(stmt).all()]


def get_agreement_for_update(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> AgreementRecord | None:
    """Lock and fetch one agreement row scoped to ``org_id`` for version serialization."""
    stmt = (
        select(
            Agreement.id,
            Agreement.org_id,
            Agreement.brand_id,
            Agreement.creator_id,
            Agreement.campaign_id,
            Agreement.title,
            Agreement.signed_on,
            Agreement.timezone,
            Agreement.status,
            Agreement.created_at,
            Agreement.updated_at,
            Agreement.created_by,
        )
        .where(Agreement.org_id == org_id, Agreement.id == agreement_id)
        .with_for_update()
    )
    row = conn.execute(stmt).one_or_none()
    return _agreement_from_row(row) if row is not None else None


@dataclass(frozen=True, slots=True)
class DocumentRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    kind: str
    version_no: int
    sha256: str
    storage_key: str
    page_count: int
    processing_status: str
    created_at: datetime
    created_by: uuid.UUID | None


def _document_from_row(row: Any) -> DocumentRecord:
    return DocumentRecord(
        id=row[0],
        org_id=row[1],
        agreement_id=row[2],
        kind=str(row[3]),
        version_no=int(row[4]),
        sha256=str(row[5]),
        storage_key=str(row[6]),
        page_count=int(row[7]),
        processing_status=str(row[8]),
        created_at=row[9],
        created_by=row[10],
    )


def _document_columns() -> tuple[Any, ...]:
    return (
        Document.id,
        Document.org_id,
        Document.agreement_id,
        Document.kind,
        Document.version_no,
        Document.sha256,
        Document.storage_key,
        Document.page_count,
        Document.processing_status,
        Document.created_at,
        Document.created_by,
    )


def get_document_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
) -> DocumentRecord | None:
    """Fetch one document record strictly scoped to ``org_id``."""
    stmt = select(*_document_columns()).where(
        Document.org_id == org_id,
        Document.id == document_id,
    )
    row = conn.execute(stmt).one_or_none()
    return _document_from_row(row) if row is not None else None


def get_document_for_update(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
) -> DocumentRecord | None:
    """Lock and fetch one document row strictly scoped to ``org_id``."""
    stmt = (
        select(*_document_columns())
        .where(
            Document.org_id == org_id,
            Document.id == document_id,
        )
        .with_for_update()
    )
    row = conn.execute(stmt).one_or_none()
    return _document_from_row(row) if row is not None else None


def get_document_by_agreement_sha256(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    sha256: str,
) -> DocumentRecord | None:
    """Check whether ``sha256`` already exists on ``agreement_id`` in ``org_id``."""
    stmt = select(*_document_columns()).where(
        Document.org_id == org_id,
        Document.agreement_id == agreement_id,
        Document.sha256 == sha256,
    )
    row = conn.execute(stmt).one_or_none()
    return _document_from_row(row) if row is not None else None


def next_document_version(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> int:
    """Return the next sequential ``version_no`` (caller must hold parent agreement lock)."""
    stmt = select(func.coalesce(func.max(Document.version_no), 0) + 1).where(
        Document.org_id == org_id,
        Document.agreement_id == agreement_id,
    )
    return int(conn.execute(stmt).scalar_one())


def insert_document(
    conn: Connection,
    *,
    document_id: uuid.UUID,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    kind: str,
    version_no: int,
    sha256: str,
    storage_key: str,
    page_count: int,
    processing_status: str,
    created_by: uuid.UUID | None,
) -> DocumentRecord:
    """Insert one document row on the caller's open connection."""
    stmt = (
        insert(Document)
        .values(
            id=document_id,
            org_id=org_id,
            agreement_id=agreement_id,
            kind=kind,
            version_no=version_no,
            sha256=sha256,
            storage_key=storage_key,
            page_count=page_count,
            processing_status=processing_status,
            created_by=created_by,
        )
        .returning(*_document_columns())
    )
    return _document_from_row(conn.execute(stmt).one())


def update_document_processing_status(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
    processing_status: str,
) -> bool:
    """Update ``documents.processing_status`` strictly scoped to ``org_id``."""
    result = conn.execute(
        update(Document)
        .where(
            Document.org_id == org_id,
            Document.id == document_id,
        )
        .values(processing_status=processing_status)
    )
    return result.rowcount == 1


def mark_document_failed_if_current(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
) -> bool:
    """Mark a document ``failed`` only while it is still ``uploaded`` or ``processing``."""
    result = conn.execute(
        update(Document)
        .where(
            Document.org_id == org_id,
            Document.id == document_id,
            Document.processing_status.in_(("uploaded", "processing")),
        )
        .values(processing_status="failed")
    )
    return result.rowcount == 1


@dataclass(frozen=True, slots=True)
class DocumentPageRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    document_id: uuid.UUID
    page_no: int
    width_pt: float
    height_pt: float
    rotation: int
    crop_box: dict[str, float]
    text_source: str
    geometry_version: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TextBlockRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    document_id: uuid.UUID
    page_no: int
    ordinal: int
    block_key: str
    section_label: str | None
    text: str
    words: list[dict[str, object]]
    bbox: dict[str, float] | None
    created_at: datetime


def upsert_document_pages(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
    pages: list[dict[str, Any]],
) -> None:
    """Idempotently upsert extracted physical pages for ``(org_id, document_id)``."""
    for page in pages:
        stmt = (
            pg_insert(DocumentPage)
            .values(
                id=uuid.uuid4(),
                org_id=org_id,
                document_id=document_id,
                page_no=page["page_no"],
                width_pt=page["width_pt"],
                height_pt=page["height_pt"],
                rotation=page["rotation"],
                crop_box=page["crop_box"],
                text_source=page["text_source"],
                geometry_version=page["geometry_version"],
                created_by=None,
            )
            .on_conflict_do_update(
                constraint="uq_document_pages_org_document_page",
                set_={
                    "width_pt": page["width_pt"],
                    "height_pt": page["height_pt"],
                    "rotation": page["rotation"],
                    "crop_box": page["crop_box"],
                    "text_source": page["text_source"],
                    "geometry_version": page["geometry_version"],
                },
            )
        )
        conn.execute(stmt)


def replace_document_text_blocks(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
    blocks: list[dict[str, Any]],
) -> None:
    """Idempotently upsert current blocks and delete any stale blocks for the document."""
    current_keys: list[str] = []
    for block in blocks:
        current_keys.append(str(block["block_key"]))
        stmt = (
            pg_insert(TextBlock)
            .values(
                id=uuid.uuid4(),
                org_id=org_id,
                document_id=document_id,
                page_no=block["page_no"],
                ordinal=block["ordinal"],
                block_key=block["block_key"],
                section_label=block["section_label"],
                text=block["text"],
                words=block["words"],
                bbox=block["bbox"],
                created_by=None,
            )
            .on_conflict_do_update(
                constraint="uq_text_blocks_org_document_block_key",
                set_={
                    "page_no": block["page_no"],
                    "ordinal": block["ordinal"],
                    "section_label": block["section_label"],
                    "text": block["text"],
                    "words": block["words"],
                    "bbox": block["bbox"],
                },
            )
        )
        conn.execute(stmt)

    if current_keys:
        conn.execute(
            delete(TextBlock).where(
                TextBlock.org_id == org_id,
                TextBlock.document_id == document_id,
                TextBlock.block_key.notin_(current_keys),
            )
        )
    else:
        conn.execute(
            delete(TextBlock).where(
                TextBlock.org_id == org_id,
                TextBlock.document_id == document_id,
            )
        )


def list_document_pages(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
) -> list[DocumentPageRecord]:
    """List physical page geometry rows ordered by ``page_no ASC``."""
    stmt = (
        select(
            DocumentPage.id,
            DocumentPage.org_id,
            DocumentPage.document_id,
            DocumentPage.page_no,
            DocumentPage.width_pt,
            DocumentPage.height_pt,
            DocumentPage.rotation,
            DocumentPage.crop_box,
            DocumentPage.text_source,
            DocumentPage.geometry_version,
            DocumentPage.created_at,
        )
        .where(
            DocumentPage.org_id == org_id,
            DocumentPage.document_id == document_id,
        )
        .order_by(DocumentPage.page_no.asc())
    )
    return [
        DocumentPageRecord(
            id=row[0],
            org_id=row[1],
            document_id=row[2],
            page_no=int(row[3]),
            width_pt=float(row[4]),
            height_pt=float(row[5]),
            rotation=int(row[6]),
            crop_box=dict(row[7]),
            text_source=str(row[8]),
            geometry_version=str(row[9]),
            created_at=row[10],
        )
        for row in conn.execute(stmt).all()
    ]


def list_document_blocks(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
    page_no: int | None = None,
    after: tuple[int, int] | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> list[TextBlockRecord]:
    """List up to ``limit + 1`` blocks ordered by ``(page_no ASC, ordinal ASC)``."""
    stmt = select(
        TextBlock.id,
        TextBlock.org_id,
        TextBlock.document_id,
        TextBlock.page_no,
        TextBlock.ordinal,
        TextBlock.block_key,
        TextBlock.section_label,
        TextBlock.text,
        TextBlock.words,
        TextBlock.bbox,
        TextBlock.created_at,
    ).where(
        TextBlock.org_id == org_id,
        TextBlock.document_id == document_id,
    )
    if page_no is not None:
        stmt = stmt.where(TextBlock.page_no == page_no)
    if after is not None:
        stmt = stmt.where(tuple_(TextBlock.page_no, TextBlock.ordinal) > after)
    stmt = stmt.order_by(TextBlock.page_no.asc(), TextBlock.ordinal.asc()).limit(limit + 1)
    return [
        TextBlockRecord(
            id=row[0],
            org_id=row[1],
            document_id=row[2],
            page_no=int(row[3]),
            ordinal=int(row[4]),
            block_key=str(row[5]),
            section_label=str(row[6]) if row[6] is not None else None,
            text=str(row[7]),
            words=list(row[8]),
            bbox=dict(row[9]) if row[9] is not None else None,
            created_at=row[10],
        )
        for row in conn.execute(stmt).all()
    ]
