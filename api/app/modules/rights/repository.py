"""SQLAlchemy Core repository for T16 draft terms, evidence, relations, and checklists.

Every query uses explicit column lists and explicit ``org_id`` predicates alongside
PostgreSQL forced RLS. Never commits, rolls back, or opens connections.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Connection, delete, func, insert, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.pagination import Cursor
from app.modules.rights.models import (
    CategoryReview,
    DraftEvidence,
    DraftRelation,
    DraftTerm,
    PublishedTerm,
    RightsVersion,
    TermEvidence,
    TermRelation,
)


@dataclass(frozen=True, slots=True)
class DraftEvidenceRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    draft_term_id: uuid.UUID
    document_id: uuid.UUID
    page_no: int
    block_ids: list[str]
    quote: str
    quote_verified: bool
    regions: list[dict[str, Any]]
    location_quality: str
    geometry_version: str | None
    created_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class DraftTermRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    document_id: uuid.UUID
    run_id: uuid.UUID | None
    term_key: str
    category: str
    schema_version: str
    payload: dict[str, Any]
    review_status: str
    flags: list[Any]
    reviewed_by: uuid.UUID | None
    row_version: int
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class DraftRelationRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    from_term_key: str
    to_term_key: str
    relation: str
    effective_from: date | None
    created_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class CategoryReviewRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    category: str
    state: str
    note: str | None
    reviewed_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    created_by: uuid.UUID | None


_DRAFT_TERM_COLUMNS = (
    DraftTerm.id,
    DraftTerm.org_id,
    DraftTerm.agreement_id,
    DraftTerm.document_id,
    DraftTerm.run_id,
    DraftTerm.term_key,
    DraftTerm.category,
    DraftTerm.schema_version,
    DraftTerm.payload,
    DraftTerm.review_status,
    DraftTerm.flags,
    DraftTerm.reviewed_by,
    DraftTerm.row_version,
    DraftTerm.created_at,
    DraftTerm.updated_at,
    DraftTerm.created_by,
)

_DRAFT_EVIDENCE_COLUMNS = (
    DraftEvidence.id,
    DraftEvidence.org_id,
    DraftEvidence.draft_term_id,
    DraftEvidence.document_id,
    DraftEvidence.page_no,
    DraftEvidence.block_ids,
    DraftEvidence.quote,
    DraftEvidence.quote_verified,
    DraftEvidence.regions,
    DraftEvidence.location_quality,
    DraftEvidence.geometry_version,
    DraftEvidence.created_at,
    DraftEvidence.created_by,
)

_DRAFT_RELATION_COLUMNS = (
    DraftRelation.id,
    DraftRelation.org_id,
    DraftRelation.agreement_id,
    DraftRelation.from_term_key,
    DraftRelation.to_term_key,
    DraftRelation.relation,
    DraftRelation.effective_from,
    DraftRelation.created_at,
    DraftRelation.created_by,
)

_CATEGORY_REVIEW_COLUMNS = (
    CategoryReview.id,
    CategoryReview.org_id,
    CategoryReview.agreement_id,
    CategoryReview.category,
    CategoryReview.state,
    CategoryReview.note,
    CategoryReview.reviewed_by,
    CategoryReview.created_at,
    CategoryReview.updated_at,
    CategoryReview.created_by,
)


def _draft_term_from_row(row: Any) -> DraftTermRecord:
    return DraftTermRecord(
        id=row[0],
        org_id=row[1],
        agreement_id=row[2],
        document_id=row[3],
        run_id=row[4],
        term_key=str(row[5]),
        category=str(row[6]),
        schema_version=str(row[7]),
        payload=dict(row[8]),
        review_status=str(row[9]),
        flags=list(row[10]),
        reviewed_by=row[11],
        row_version=int(row[12]),
        created_at=row[13],
        updated_at=row[14],
        created_by=row[15],
    )


def _draft_evidence_from_row(row: Any) -> DraftEvidenceRecord:
    return DraftEvidenceRecord(
        id=row[0],
        org_id=row[1],
        draft_term_id=row[2],
        document_id=row[3],
        page_no=int(row[4]),
        block_ids=[str(item) for item in row[5]],
        quote=str(row[6]),
        quote_verified=bool(row[7]),
        regions=[dict(item) for item in row[8]],
        location_quality=str(row[9]),
        geometry_version=str(row[10]) if row[10] is not None else None,
        created_at=row[11],
        created_by=row[12],
    )


def _draft_relation_from_row(row: Any) -> DraftRelationRecord:
    return DraftRelationRecord(
        id=row[0],
        org_id=row[1],
        agreement_id=row[2],
        from_term_key=str(row[3]),
        to_term_key=str(row[4]),
        relation=str(row[5]),
        effective_from=row[6],
        created_at=row[7],
        created_by=row[8],
    )


def _category_review_from_row(row: Any) -> CategoryReviewRecord:
    return CategoryReviewRecord(
        id=row[0],
        org_id=row[1],
        agreement_id=row[2],
        category=str(row[3]),
        state=str(row[4]),
        note=str(row[5]) if row[5] is not None else None,
        reviewed_by=row[6],
        created_at=row[7],
        updated_at=row[8],
        created_by=row[9],
    )


def list_draft_terms(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    for_update: bool = False,
) -> list[DraftTermRecord]:
    stmt = select(*_DRAFT_TERM_COLUMNS).where(
        DraftTerm.org_id == org_id,
        DraftTerm.agreement_id == agreement_id,
    )
    if for_update:
        # Lock rows in deterministic ID order to match the approved publication lock hierarchy.
        stmt = stmt.order_by(DraftTerm.id.asc()).with_for_update()
    else:
        stmt = stmt.order_by(DraftTerm.category.asc(), DraftTerm.term_key.asc(), DraftTerm.id.asc())
    return [_draft_term_from_row(row) for row in conn.execute(stmt).all()]


def get_draft_term_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    draft_term_id: uuid.UUID,
) -> DraftTermRecord | None:
    stmt = select(*_DRAFT_TERM_COLUMNS).where(
        DraftTerm.org_id == org_id,
        DraftTerm.id == draft_term_id,
    )
    row = conn.execute(stmt).one_or_none()
    return _draft_term_from_row(row) if row is not None else None


def get_draft_term_by_key(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    term_key: str,
) -> DraftTermRecord | None:
    stmt = select(*_DRAFT_TERM_COLUMNS).where(
        DraftTerm.org_id == org_id,
        DraftTerm.agreement_id == agreement_id,
        DraftTerm.term_key == term_key,
    )
    row = conn.execute(stmt).one_or_none()
    return _draft_term_from_row(row) if row is not None else None


def insert_draft_term(
    conn: Connection,
    *,
    draft_term_id: uuid.UUID,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    document_id: uuid.UUID,
    term_key: str,
    category: str,
    schema_version: str,
    payload: dict[str, Any],
    review_status: str,
    flags: list[Any],
    created_by: uuid.UUID | None,
) -> DraftTermRecord:
    stmt = (
        insert(DraftTerm)
        .values(
            id=draft_term_id,
            org_id=org_id,
            agreement_id=agreement_id,
            document_id=document_id,
            run_id=None,
            term_key=term_key,
            category=category,
            schema_version=schema_version,
            payload=payload,
            review_status=review_status,
            flags=flags,
            reviewed_by=None,
            row_version=1,
            created_by=created_by,
        )
        .returning(*_DRAFT_TERM_COLUMNS)
    )
    return _draft_term_from_row(conn.execute(stmt).one())


def update_draft_term_cas(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    draft_term_id: uuid.UUID,
    expected_row_version: int,
    category: str,
    payload: dict[str, Any],
    review_status: str,
    reviewed_by: uuid.UUID | None,
) -> DraftTermRecord | None:
    """Atomically update a draft term if ``row_version`` matches; always bumps ``updated_at``."""
    stmt = (
        update(DraftTerm)
        .where(
            DraftTerm.org_id == org_id,
            DraftTerm.id == draft_term_id,
            DraftTerm.row_version == expected_row_version,
        )
        .values(
            category=category,
            payload=payload,
            review_status=review_status,
            reviewed_by=reviewed_by,
            row_version=DraftTerm.row_version + 1,
            updated_at=func.now(),
        )
        .returning(*_DRAFT_TERM_COLUMNS)
    )
    row = conn.execute(stmt).one_or_none()
    return _draft_term_from_row(row) if row is not None else None


def list_draft_evidence_for_terms(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    draft_term_ids: Sequence[uuid.UUID],
    for_update: bool = False,
) -> list[DraftEvidenceRecord]:
    if not draft_term_ids:
        return []
    stmt = select(*_DRAFT_EVIDENCE_COLUMNS).where(
        DraftEvidence.org_id == org_id,
        DraftEvidence.draft_term_id.in_(list(draft_term_ids)),
    )
    if for_update:
        stmt = stmt.order_by(DraftEvidence.id.asc()).with_for_update()
    else:
        stmt = stmt.order_by(
            DraftEvidence.draft_term_id.asc(),
            DraftEvidence.page_no.asc(),
            DraftEvidence.created_at.asc(),
            DraftEvidence.id.asc(),
        )
    return [_draft_evidence_from_row(row) for row in conn.execute(stmt).all()]


def insert_draft_evidence_rows(
    conn: Connection,
    *,
    rows: Sequence[dict[str, Any]],
) -> list[DraftEvidenceRecord]:
    if not rows:
        return []
    stmt = insert(DraftEvidence).values(list(rows)).returning(*_DRAFT_EVIDENCE_COLUMNS)
    return [_draft_evidence_from_row(row) for row in conn.execute(stmt).all()]


def delete_draft_evidence_for_term(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    draft_term_id: uuid.UUID,
) -> int:
    stmt = delete(DraftEvidence).where(
        DraftEvidence.org_id == org_id,
        DraftEvidence.draft_term_id == draft_term_id,
    )
    result = conn.execute(stmt)
    return int(result.rowcount or 0)


def list_draft_relations(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    for_update: bool = False,
) -> list[DraftRelationRecord]:
    stmt = select(*_DRAFT_RELATION_COLUMNS).where(
        DraftRelation.org_id == org_id,
        DraftRelation.agreement_id == agreement_id,
    )
    if for_update:
        stmt = stmt.order_by(DraftRelation.id.asc()).with_for_update()
    else:
        stmt = stmt.order_by(
            DraftRelation.relation.asc(),
            DraftRelation.from_term_key.asc(),
            DraftRelation.to_term_key.asc(),
            DraftRelation.id.asc(),
        )
    return [_draft_relation_from_row(row) for row in conn.execute(stmt).all()]


def get_draft_relation_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    relation_id: uuid.UUID,
) -> DraftRelationRecord | None:
    stmt = select(*_DRAFT_RELATION_COLUMNS).where(
        DraftRelation.org_id == org_id,
        DraftRelation.id == relation_id,
    )
    row = conn.execute(stmt).one_or_none()
    return _draft_relation_from_row(row) if row is not None else None


def insert_draft_relation(
    conn: Connection,
    *,
    relation_id: uuid.UUID,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    from_term_key: str,
    to_term_key: str,
    relation: str,
    effective_from: date | None,
    created_by: uuid.UUID | None,
) -> DraftRelationRecord:
    stmt = (
        insert(DraftRelation)
        .values(
            id=relation_id,
            org_id=org_id,
            agreement_id=agreement_id,
            from_term_key=from_term_key,
            to_term_key=to_term_key,
            relation=relation,
            effective_from=effective_from,
            created_by=created_by,
        )
        .returning(*_DRAFT_RELATION_COLUMNS)
    )
    return _draft_relation_from_row(conn.execute(stmt).one())


def delete_draft_relation(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    relation_id: uuid.UUID,
) -> bool:
    stmt = delete(DraftRelation).where(
        DraftRelation.org_id == org_id,
        DraftRelation.id == relation_id,
    )
    result = conn.execute(stmt)
    return int(result.rowcount or 0) > 0


def list_category_reviews(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    for_update: bool = False,
) -> list[CategoryReviewRecord]:
    stmt = (
        select(*_CATEGORY_REVIEW_COLUMNS)
        .where(CategoryReview.org_id == org_id, CategoryReview.agreement_id == agreement_id)
        .order_by(CategoryReview.category.asc())
    )
    if for_update:
        stmt = stmt.with_for_update()
    return [_category_review_from_row(row) for row in conn.execute(stmt).all()]


def get_category_review(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    category: str,
) -> CategoryReviewRecord | None:
    stmt = select(*_CATEGORY_REVIEW_COLUMNS).where(
        CategoryReview.org_id == org_id,
        CategoryReview.agreement_id == agreement_id,
        CategoryReview.category == category,
    )
    row = conn.execute(stmt).one_or_none()
    return _category_review_from_row(row) if row is not None else None


def upsert_category_review(
    conn: Connection,
    *,
    review_id: uuid.UUID,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    category: str,
    state: str,
    note: str | None,
    reviewed_by: uuid.UUID | None,
    created_by: uuid.UUID | None,
) -> CategoryReviewRecord:
    """Insert or update one checklist answer; explicitly bumps ``updated_at`` on conflict."""
    stmt = (
        pg_insert(CategoryReview)
        .values(
            id=review_id,
            org_id=org_id,
            agreement_id=agreement_id,
            category=category,
            state=state,
            note=note,
            reviewed_by=reviewed_by,
            created_by=created_by,
        )
        .on_conflict_do_update(
            constraint="uq_category_reviews_org_agreement_category",
            set_={
                "state": state,
                "note": note,
                "reviewed_by": reviewed_by,
                "updated_at": func.now(),
            },
            where=CategoryReview.org_id == org_id,
        )
        .returning(*_CATEGORY_REVIEW_COLUMNS)
    )
    return _category_review_from_row(conn.execute(stmt).one())


# ---------------------------------------------------------------------------
# T17-B immutable published rights repositories (SELECT + INSERT only)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RightsVersionRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    agreement_id: uuid.UUID
    version_no: int
    category_states: dict[str, str]
    reviewed_document_ids: list[str]
    terminated_effective_on: date | None
    published_by: uuid.UUID | None
    published_at: datetime
    created_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class PublishedTermRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    rights_version_id: uuid.UUID
    term_key: str
    category: str
    payload: dict[str, Any]
    payload_hash: str
    schema_version: str
    source_document_id: uuid.UUID
    created_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class TermRelationRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    rights_version_id: uuid.UUID
    from_term_id: uuid.UUID
    to_term_id: uuid.UUID
    relation: str
    effective_from: date | None
    created_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class TermEvidenceRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    term_id: uuid.UUID
    document_id: uuid.UUID
    page_no: int
    block_ids: list[str]
    quote: str
    quote_verified: bool
    regions: list[dict[str, Any]]
    location_quality: str
    geometry_version: str | None
    created_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class LatestPublishedRightRow:
    term: PublishedTermRecord
    agreement_id: uuid.UUID
    version_no: int
    category_states: dict[str, str]
    terminated_effective_on: date | None
    published_at: datetime


_RIGHTS_VERSION_COLUMNS = (
    RightsVersion.id,
    RightsVersion.org_id,
    RightsVersion.agreement_id,
    RightsVersion.version_no,
    RightsVersion.category_states,
    RightsVersion.reviewed_document_ids,
    RightsVersion.terminated_effective_on,
    RightsVersion.published_by,
    RightsVersion.published_at,
    RightsVersion.created_at,
    RightsVersion.created_by,
)

_PUBLISHED_TERM_COLUMNS = (
    PublishedTerm.id,
    PublishedTerm.org_id,
    PublishedTerm.rights_version_id,
    PublishedTerm.term_key,
    PublishedTerm.category,
    PublishedTerm.payload,
    PublishedTerm.payload_hash,
    PublishedTerm.schema_version,
    PublishedTerm.source_document_id,
    PublishedTerm.created_at,
    PublishedTerm.created_by,
)

_TERM_RELATION_COLUMNS = (
    TermRelation.id,
    TermRelation.org_id,
    TermRelation.rights_version_id,
    TermRelation.from_term_id,
    TermRelation.to_term_id,
    TermRelation.relation,
    TermRelation.effective_from,
    TermRelation.created_at,
    TermRelation.created_by,
)

_TERM_EVIDENCE_COLUMNS = (
    TermEvidence.id,
    TermEvidence.org_id,
    TermEvidence.term_id,
    TermEvidence.document_id,
    TermEvidence.page_no,
    TermEvidence.block_ids,
    TermEvidence.quote,
    TermEvidence.quote_verified,
    TermEvidence.regions,
    TermEvidence.location_quality,
    TermEvidence.geometry_version,
    TermEvidence.created_at,
    TermEvidence.created_by,
)


def _rights_version_from_row(row: Any) -> RightsVersionRecord:
    return RightsVersionRecord(
        id=row[0],
        org_id=row[1],
        agreement_id=row[2],
        version_no=int(row[3]),
        category_states=dict(row[4]),
        reviewed_document_ids=[str(item) for item in row[5]],
        terminated_effective_on=row[6],
        published_by=row[7],
        published_at=row[8],
        created_at=row[9],
        created_by=row[10],
    )


def _published_term_from_row(row: Any) -> PublishedTermRecord:
    return PublishedTermRecord(
        id=row[0],
        org_id=row[1],
        rights_version_id=row[2],
        term_key=str(row[3]),
        category=str(row[4]),
        payload=dict(row[5]),
        payload_hash=str(row[6]),
        schema_version=str(row[7]),
        source_document_id=row[8],
        created_at=row[9],
        created_by=row[10],
    )


def _term_relation_from_row(row: Any) -> TermRelationRecord:
    return TermRelationRecord(
        id=row[0],
        org_id=row[1],
        rights_version_id=row[2],
        from_term_id=row[3],
        to_term_id=row[4],
        relation=str(row[5]),
        effective_from=row[6],
        created_at=row[7],
        created_by=row[8],
    )


def _term_evidence_from_row(row: Any) -> TermEvidenceRecord:
    return TermEvidenceRecord(
        id=row[0],
        org_id=row[1],
        term_id=row[2],
        document_id=row[3],
        page_no=int(row[4]),
        block_ids=[str(item) for item in row[5]],
        quote=str(row[6]),
        quote_verified=bool(row[7]),
        regions=[dict(item) for item in row[8]],
        location_quality=str(row[9]),
        geometry_version=str(row[10]) if row[10] is not None else None,
        created_at=row[11],
        created_by=row[12],
    )


def get_next_rights_version_no(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> int:
    stmt = select(func.coalesce(func.max(RightsVersion.version_no), 0) + 1).where(
        RightsVersion.org_id == org_id,
        RightsVersion.agreement_id == agreement_id,
    )
    return int(conn.execute(stmt).scalar_one())


def insert_rights_version(
    conn: Connection,
    *,
    rights_version_id: uuid.UUID,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    version_no: int,
    category_states: dict[str, str],
    reviewed_document_ids: Sequence[str],
    terminated_effective_on: date | None,
    published_by: uuid.UUID | None,
    created_by: uuid.UUID | None,
) -> RightsVersionRecord:
    stmt = (
        insert(RightsVersion)
        .values(
            id=rights_version_id,
            org_id=org_id,
            agreement_id=agreement_id,
            version_no=version_no,
            category_states=category_states,
            reviewed_document_ids=list(reviewed_document_ids),
            terminated_effective_on=terminated_effective_on,
            published_by=published_by,
            created_by=created_by,
        )
        .returning(*_RIGHTS_VERSION_COLUMNS)
    )
    return _rights_version_from_row(conn.execute(stmt).one())


def insert_published_terms(
    conn: Connection,
    *,
    rows: Sequence[dict[str, Any]],
) -> list[PublishedTermRecord]:
    if not rows:
        return []
    stmt = insert(PublishedTerm).values(list(rows)).returning(*_PUBLISHED_TERM_COLUMNS)
    return [_published_term_from_row(row) for row in conn.execute(stmt).all()]


def insert_term_relations(
    conn: Connection,
    *,
    rows: Sequence[dict[str, Any]],
) -> list[TermRelationRecord]:
    if not rows:
        return []
    stmt = insert(TermRelation).values(list(rows)).returning(*_TERM_RELATION_COLUMNS)
    return [_term_relation_from_row(row) for row in conn.execute(stmt).all()]


def insert_term_evidence_rows(
    conn: Connection,
    *,
    rows: Sequence[dict[str, Any]],
) -> list[TermEvidenceRecord]:
    if not rows:
        return []
    stmt = insert(TermEvidence).values(list(rows)).returning(*_TERM_EVIDENCE_COLUMNS)
    return [_term_evidence_from_row(row) for row in conn.execute(stmt).all()]


def list_rights_versions(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> list[RightsVersionRecord]:
    stmt = (
        select(*_RIGHTS_VERSION_COLUMNS)
        .where(RightsVersion.org_id == org_id, RightsVersion.agreement_id == agreement_id)
        .order_by(RightsVersion.version_no.desc(), RightsVersion.id.desc())
    )
    return [_rights_version_from_row(row) for row in conn.execute(stmt).all()]


def list_published_terms_for_versions(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    rights_version_ids: Sequence[uuid.UUID],
) -> list[PublishedTermRecord]:
    if not rights_version_ids:
        return []
    stmt = (
        select(*_PUBLISHED_TERM_COLUMNS)
        .where(
            PublishedTerm.org_id == org_id,
            PublishedTerm.rights_version_id.in_(list(rights_version_ids)),
        )
        .order_by(
            PublishedTerm.rights_version_id.asc(),
            PublishedTerm.category.asc(),
            PublishedTerm.term_key.asc(),
            PublishedTerm.id.asc(),
        )
    )
    return [_published_term_from_row(row) for row in conn.execute(stmt).all()]


def list_published_relations_for_versions(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    rights_version_ids: Sequence[uuid.UUID],
) -> list[TermRelationRecord]:
    if not rights_version_ids:
        return []
    stmt = (
        select(*_TERM_RELATION_COLUMNS)
        .where(
            TermRelation.org_id == org_id,
            TermRelation.rights_version_id.in_(list(rights_version_ids)),
        )
        .order_by(
            TermRelation.rights_version_id.asc(),
            TermRelation.relation.asc(),
            TermRelation.from_term_id.asc(),
            TermRelation.to_term_id.asc(),
            TermRelation.id.asc(),
        )
    )
    return [_term_relation_from_row(row) for row in conn.execute(stmt).all()]


def list_term_evidence_for_terms(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    term_ids: Sequence[uuid.UUID],
) -> list[TermEvidenceRecord]:
    if not term_ids:
        return []
    stmt = (
        select(*_TERM_EVIDENCE_COLUMNS)
        .where(
            TermEvidence.org_id == org_id,
            TermEvidence.term_id.in_(list(term_ids)),
        )
        .order_by(
            TermEvidence.term_id.asc(),
            TermEvidence.page_no.asc(),
            TermEvidence.created_at.asc(),
            TermEvidence.id.asc(),
        )
    )
    return [_term_evidence_from_row(row) for row in conn.execute(stmt).all()]


def list_latest_published_rights(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID | None = None,
    category: str | None = None,
    cursor: Cursor | None = None,
    limit: int = 50,
) -> list[LatestPublishedRightRow]:
    """Return effective terms from each agreement's latest published rights version only."""
    latest_subq = (
        select(
            RightsVersion.id.label("rv_id"),
            RightsVersion.org_id.label("rv_org_id"),
            RightsVersion.agreement_id.label("rv_agreement_id"),
            RightsVersion.version_no.label("rv_version_no"),
            RightsVersion.category_states.label("rv_category_states"),
            RightsVersion.terminated_effective_on.label("rv_terminated_effective_on"),
            RightsVersion.published_at.label("rv_published_at"),
        )
        .where(RightsVersion.org_id == org_id)
        .distinct(RightsVersion.org_id, RightsVersion.agreement_id)
        .order_by(
            RightsVersion.org_id.asc(),
            RightsVersion.agreement_id.asc(),
            RightsVersion.version_no.desc(),
        )
    )
    if agreement_id is not None:
        latest_subq = latest_subq.where(RightsVersion.agreement_id == agreement_id)
    latest_sq = latest_subq.subquery("latest_rights_versions")

    stmt = (
        select(
            *_PUBLISHED_TERM_COLUMNS,
            latest_sq.c.rv_agreement_id,
            latest_sq.c.rv_version_no,
            latest_sq.c.rv_category_states,
            latest_sq.c.rv_terminated_effective_on,
            latest_sq.c.rv_published_at,
        )
        .join(
            latest_sq,
            (PublishedTerm.org_id == latest_sq.c.rv_org_id)
            & (PublishedTerm.rights_version_id == latest_sq.c.rv_id),
        )
        .where(PublishedTerm.org_id == org_id)
    )
    if category is not None:
        stmt = stmt.where(PublishedTerm.category == category)
    if cursor is not None:
        stmt = stmt.where(
            tuple_(PublishedTerm.created_at, PublishedTerm.id) < (cursor.created_at, cursor.id)
        )
    stmt = stmt.order_by(PublishedTerm.created_at.desc(), PublishedTerm.id.desc()).limit(limit + 1)

    rows: list[LatestPublishedRightRow] = []
    for row in conn.execute(stmt).all():
        rows.append(
            LatestPublishedRightRow(
                term=_published_term_from_row(row),
                agreement_id=row[11],
                version_no=int(row[12]),
                category_states=dict(row[13]),
                terminated_effective_on=row[14],
                published_at=row[15],
            )
        )
    return rows
