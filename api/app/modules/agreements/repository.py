import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Connection, func, insert, select

from app.core.pagination import DEFAULT_PAGE_LIMIT, Cursor, keyset_desc_filter
from app.modules.agreements.models import Agreement, Document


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
