"""Service layer for T16 draft terms, relations, server-verified evidence, and checklists.

Owns authorization, transactions, module boundaries, validation, and atomic audit writes.
Never imports ``app.modules.agreements.repository``.
"""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from typing import Any, cast

from psycopg.errors import UniqueViolation
from pydantic import ValidationError
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.core.errors import ProblemError
from app.core.pagination import (
    DEFAULT_PAGE_LIMIT,
    build_cursor_page,
    decode_cursor,
    normalize_limit,
)
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.agreements import service as agreements_service
from app.modules.audit import service as audit_service
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.identity import service as identity_service
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext
from app.modules.rights import evidence as evidence_verifier
from app.modules.rights import publish as publish_rules
from app.modules.rights import repository
from app.modules.rights.repository import (
    CategoryReviewRecord,
    DraftEvidenceRecord,
    DraftRelationRecord,
    DraftTermRecord,
    LatestPublishedRightRow,
    PublishedTermRecord,
    TermEvidenceRecord,
    TermRelationRecord,
)
from app.modules.rights.schemas import (
    CategoryReviewListResponse,
    CategoryReviewResponse,
    CategoryReviewState,
    CategoryReviewUpsertRequest,
    DraftEvidenceInput,
    DraftEvidenceResponse,
    DraftRelationCreateRequest,
    DraftRelationListResponse,
    DraftRelationResponse,
    DraftReviewStatus,
    DraftTermCreateRequest,
    DraftTermListResponse,
    DraftTermResponse,
    DraftTermUpdateRequest,
    LocationQuality,
    PublishedRightItemResponse,
    PublishedRightsListResponse,
    PublishedTermResponse,
    PublishRightsRequest,
    RightsVersionListResponse,
    RightsVersionResponse,
    TermCategory,
    TermEvidenceResponse,
    TermRelationResponse,
)
from app.rights_engine.matching import RelationKind
from app.rights_engine.types import TERM_ADAPTER, EditingTerm, UsageTerm

_TERM_SCHEMA_VERSION = "1.0"
_DRAFT_TERM_UNIQUE_CONSTRAINT = "uq_draft_terms_org_agreement_term_key"
_DRAFT_RELATION_UNIQUE_CONSTRAINT = "uq_draft_relations_org_agreement_endpoints_kind"


def _is_unique_violation(exc: IntegrityError, constraint_name: str) -> bool:
    orig = exc.orig
    if not isinstance(orig, UniqueViolation):
        return False
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) == constraint_name


def _draft_term_not_found() -> ProblemError:
    return ProblemError(
        status_code=404,
        code="draft_term_not_found",
        title="Draft term not found",
    )


def _draft_relation_not_found() -> ProblemError:
    return ProblemError(
        status_code=404,
        code="draft_relation_not_found",
        title="Draft relation not found",
    )


def _evidence_response(record: DraftEvidenceRecord) -> DraftEvidenceResponse:
    return DraftEvidenceResponse(
        id=record.id,
        draft_term_id=record.draft_term_id,
        document_id=record.document_id,
        page_no=record.page_no,
        block_ids=record.block_ids,
        quote=record.quote,
        quote_verified=record.quote_verified,
        regions=record.regions,
        location_quality=cast(LocationQuality, record.location_quality),
        geometry_version=record.geometry_version,
        created_at=record.created_at,
        created_by=record.created_by,
    )


def _draft_term_response(
    record: DraftTermRecord,
    evidence_records: Sequence[DraftEvidenceRecord],
) -> DraftTermResponse:
    return DraftTermResponse(
        id=record.id,
        org_id=record.org_id,
        agreement_id=record.agreement_id,
        document_id=record.document_id,
        run_id=record.run_id,
        term_key=record.term_key,
        category=cast(TermCategory, record.category),
        schema_version=record.schema_version,
        payload=record.payload,
        review_status=cast(DraftReviewStatus, record.review_status),
        flags=record.flags,
        reviewed_by=record.reviewed_by,
        row_version=record.row_version,
        evidence=[_evidence_response(item) for item in evidence_records],
        created_at=record.created_at,
        updated_at=record.updated_at,
        created_by=record.created_by,
    )


def _draft_relation_response(record: DraftRelationRecord) -> DraftRelationResponse:
    return DraftRelationResponse(
        id=record.id,
        org_id=record.org_id,
        agreement_id=record.agreement_id,
        from_term_key=record.from_term_key,
        to_term_key=record.to_term_key,
        relation=cast(RelationKind, record.relation),
        effective_from=record.effective_from,
        created_at=record.created_at,
        created_by=record.created_by,
    )


def _category_review_response(record: CategoryReviewRecord) -> CategoryReviewResponse:
    return CategoryReviewResponse(
        id=record.id,
        org_id=record.org_id,
        agreement_id=record.agreement_id,
        category=cast(TermCategory, record.category),
        state=cast(CategoryReviewState, record.state),
        note=record.note,
        reviewed_by=record.reviewed_by,
        created_at=record.created_at,
        updated_at=record.updated_at,
        created_by=record.created_by,
    )


def _draft_term_snapshot(record: DraftTermRecord, *, evidence_count: int) -> dict[str, Any]:
    return {
        "id": record.id,
        "agreement_id": record.agreement_id,
        "document_id": record.document_id,
        "term_key": record.term_key,
        "category": record.category,
        "schema_version": record.schema_version,
        "payload": record.payload,
        "review_status": record.review_status,
        "reviewed_by": record.reviewed_by,
        "row_version": record.row_version,
        "evidence_count": evidence_count,
    }


def _draft_relation_snapshot(record: DraftRelationRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "agreement_id": record.agreement_id,
        "from_term_key": record.from_term_key,
        "to_term_key": record.to_term_key,
        "relation": record.relation,
        "effective_from": record.effective_from,
    }


def _category_review_snapshot(record: CategoryReviewRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "agreement_id": record.agreement_id,
        "category": record.category,
        "state": record.state,
        "note": record.note,
        "reviewed_by": record.reviewed_by,
    }


def _prepare_evidence_rows(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    draft_term_id: uuid.UUID,
    created_by: uuid.UUID | None,
    items: Sequence[DraftEvidenceInput],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in items:
        agreements_service.ensure_document_in_agreement(
            conn,
            org_id=org_id,
            agreement_id=agreement_id,
            document_id=item.document_id,
        )
        page_ctx = agreements_service.get_page_evidence_context(
            conn,
            org_id=org_id,
            document_id=item.document_id,
            page_no=item.page_no,
        )
        verified = evidence_verifier.verify_draft_evidence(
            quote=item.quote,
            regions=[region.model_dump() for region in item.regions],
            geometry_version=item.geometry_version,
            page_text_source=page_ctx.text_source if page_ctx is not None else None,
            page_geometry_version=page_ctx.geometry_version if page_ctx is not None else None,
            page_block_texts=page_ctx.block_texts if page_ctx is not None else (),
        )
        rows.append(
            {
                "id": uuid.uuid4(),
                "org_id": org_id,
                "draft_term_id": draft_term_id,
                "document_id": item.document_id,
                "page_no": item.page_no,
                "block_ids": list(item.block_ids),
                "quote": item.quote,
                "quote_verified": verified.quote_verified,
                "regions": list(verified.regions),
                "location_quality": verified.location_quality,
                "geometry_version": verified.geometry_version,
                "created_by": created_by,
            }
        )
    return rows


def _term_effect(term_payload: dict[str, Any]) -> str | None:
    try:
        term = TERM_ADAPTER.validate_python(term_payload)
    except ValidationError as exc:
        raise ProblemError(
            status_code=422,
            code="invalid_relation_endpoints",
            title="Relation endpoint term payload is invalid",
        ) from exc
    if isinstance(term, (UsageTerm, EditingTerm)):
        return term.effect
    return None


def _assert_category_matches_payload(*, category: str, payload_category: object) -> None:
    if payload_category != category:
        raise ProblemError(
            status_code=422,
            code="category_mismatch",
            title="Draft term category must match payload.category",
        )


def list_draft_terms(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
) -> DraftTermListResponse:
    """List all draft terms and attached evidence for an agreement in the active org."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        agreements_service.ensure_agreement_exists(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )
        terms = repository.list_draft_terms(conn, org_id=context.org.id, agreement_id=agreement_id)
        evidence_rows = repository.list_draft_evidence_for_terms(
            conn,
            org_id=context.org.id,
            draft_term_ids=[term.id for term in terms],
        )

    evidence_by_term: dict[uuid.UUID, list[DraftEvidenceRecord]] = defaultdict(list)
    for ev in evidence_rows:
        evidence_by_term[ev.draft_term_id].append(ev)

    return DraftTermListResponse(
        items=[_draft_term_response(term, evidence_by_term.get(term.id, [])) for term in terms]
    )


def create_draft_term(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
    body: DraftTermCreateRequest,
    raw_request_id: str | None = None,
) -> DraftTermResponse:
    """Create a human-authored draft term with server-verified evidence and audit event."""
    _assert_category_matches_payload(category=body.category, payload_category=body.payload.category)
    request_id = audit_service.resolve_request_id(raw_request_id)
    draft_term_id = uuid.uuid4()
    payload_dict = body.payload.model_dump(mode="json")

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.CONFIRM_AND_PUBLISH_RIGHTS,
        )
        agreements_service.ensure_agreement_exists(conn, org_id=org.id, agreement_id=agreement_id)
        agreements_service.ensure_document_in_agreement(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
            document_id=body.document_id,
        )
        evidence_values = _prepare_evidence_rows(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
            draft_term_id=draft_term_id,
            created_by=context.session.user_id,
            items=body.evidence,
        )
        try:
            created = repository.insert_draft_term(
                conn,
                draft_term_id=draft_term_id,
                org_id=org.id,
                agreement_id=agreement_id,
                document_id=body.document_id,
                term_key=body.term_key,
                category=body.category,
                schema_version=_TERM_SCHEMA_VERSION,
                payload=payload_dict,
                review_status=body.review_status,
                flags=[],
                created_by=context.session.user_id,
            )
        except IntegrityError as exc:
            if _is_unique_violation(exc, _DRAFT_TERM_UNIQUE_CONSTRAINT):
                raise ProblemError(
                    status_code=409,
                    code="duplicate_term_key",
                    title="A draft term with this term_key already exists for this agreement",
                ) from exc
            raise

        created_evidence = repository.insert_draft_evidence_rows(conn, rows=evidence_values)
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.DRAFT_TERM_CREATED,
            entity_type=AuditEntityType.DRAFT_TERM,
            entity_id=created.id,
            before=None,
            after=_draft_term_snapshot(created, evidence_count=len(created_evidence)),
            request_id=request_id,
        )

    return _draft_term_response(created, created_evidence)


def update_draft_term(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    draft_term_id: uuid.UUID,
    body: DraftTermUpdateRequest,
    raw_request_id: str | None = None,
) -> DraftTermResponse:
    """Update a draft term using optimistic ``row_version`` locking and atomic audit write."""
    request_id = audit_service.resolve_request_id(raw_request_id)

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.CONFIRM_AND_PUBLISH_RIGHTS,
        )
        existing = repository.get_draft_term_by_id(
            conn,
            org_id=org.id,
            draft_term_id=draft_term_id,
        )
        if existing is None:
            raise _draft_term_not_found()

        new_category = existing.category if body.category is None else body.category
        if body.payload is not None:
            _assert_category_matches_payload(
                category=new_category,
                payload_category=body.payload.category,
            )
            new_payload = body.payload.model_dump(mode="json")
        else:
            _assert_category_matches_payload(
                category=new_category,
                payload_category=existing.payload.get("category"),
            )
            new_payload = existing.payload

        new_review_status = (
            existing.review_status if body.review_status is None else body.review_status
        )
        replace_evidence = body.evidence is not None
        prepared_evidence: list[dict[str, Any]] = []
        if body.evidence is not None:
            prepared_evidence = _prepare_evidence_rows(
                conn,
                org_id=org.id,
                agreement_id=existing.agreement_id,
                draft_term_id=existing.id,
                created_by=context.session.user_id,
                items=body.evidence,
            )

        existing_evidence = repository.list_draft_evidence_for_terms(
            conn,
            org_id=org.id,
            draft_term_ids=[existing.id],
        )

        updated = repository.update_draft_term_cas(
            conn,
            org_id=org.id,
            draft_term_id=existing.id,
            expected_row_version=body.row_version,
            category=new_category,
            payload=new_payload,
            review_status=new_review_status,
            reviewed_by=context.session.user_id,
        )
        if updated is None:
            raise ProblemError(
                status_code=409,
                code="row_version_conflict",
                title="Draft term was modified concurrently; reload and retry",
            )

        if replace_evidence:
            repository.delete_draft_evidence_for_term(
                conn,
                org_id=org.id,
                draft_term_id=existing.id,
            )
            final_evidence = repository.insert_draft_evidence_rows(conn, rows=prepared_evidence)
        else:
            final_evidence = existing_evidence

        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.DRAFT_TERM_UPDATED,
            entity_type=AuditEntityType.DRAFT_TERM,
            entity_id=updated.id,
            before=_draft_term_snapshot(existing, evidence_count=len(existing_evidence)),
            after=_draft_term_snapshot(updated, evidence_count=len(final_evidence)),
            request_id=request_id,
        )

    return _draft_term_response(updated, final_evidence)


def list_draft_relations(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
) -> DraftRelationListResponse:
    """List all draft relations for an agreement in the active org."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        agreements_service.ensure_agreement_exists(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )
        relations = repository.list_draft_relations(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )

    return DraftRelationListResponse(items=[_draft_relation_response(rel) for rel in relations])


def create_draft_relation(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
    body: DraftRelationCreateRequest,
    raw_request_id: str | None = None,
) -> DraftRelationResponse:
    """Create a validated draft relation between two draft terms in the same agreement."""
    if body.from_term_key == body.to_term_key:
        raise ProblemError(
            status_code=422,
            code="self_loop_relation",
            title="A draft relation cannot reference the same term on both sides",
        )
    if body.effective_from is not None and body.relation != "replaces":
        raise ProblemError(
            status_code=422,
            code="invalid_effective_from",
            title="effective_from is only permitted on 'replaces' relations",
        )

    from_term_key = body.from_term_key
    to_term_key = body.to_term_key
    if body.relation == "contradicts" and from_term_key > to_term_key:
        from_term_key, to_term_key = to_term_key, from_term_key

    request_id = audit_service.resolve_request_id(raw_request_id)
    relation_id = uuid.uuid4()

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.CONFIRM_AND_PUBLISH_RIGHTS,
        )
        agreements_service.ensure_agreement_exists(conn, org_id=org.id, agreement_id=agreement_id)
        from_term = repository.get_draft_term_by_key(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
            term_key=from_term_key,
        )
        to_term = repository.get_draft_term_by_key(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
            term_key=to_term_key,
        )
        if from_term is None or to_term is None:
            raise _draft_term_not_found()

        if body.relation == "exception_to":
            if from_term.category != to_term.category:
                raise ProblemError(
                    status_code=422,
                    code="invalid_relation_endpoints",
                    title="exception_to relation must link terms in the same category",
                )
            from_effect = _term_effect(from_term.payload)
            to_effect = _term_effect(to_term.payload)
            if from_effect is None or to_effect is None or from_effect == to_effect:
                raise ProblemError(
                    status_code=422,
                    code="invalid_relation_endpoints",
                    title="exception_to relation must link terms with opposite effects",
                )

        try:
            created = repository.insert_draft_relation(
                conn,
                relation_id=relation_id,
                org_id=org.id,
                agreement_id=agreement_id,
                from_term_key=from_term_key,
                to_term_key=to_term_key,
                relation=body.relation,
                effective_from=body.effective_from,
                created_by=context.session.user_id,
            )
        except IntegrityError as exc:
            if _is_unique_violation(exc, _DRAFT_RELATION_UNIQUE_CONSTRAINT):
                raise ProblemError(
                    status_code=409,
                    code="duplicate_relation",
                    title="This relation already exists for this agreement",
                ) from exc
            raise

        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.DRAFT_RELATION_CREATED,
            entity_type=AuditEntityType.DRAFT_RELATION,
            entity_id=created.id,
            before=None,
            after=_draft_relation_snapshot(created),
            request_id=request_id,
        )

    return _draft_relation_response(created)


def delete_draft_relation(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    relation_id: uuid.UUID,
    raw_request_id: str | None = None,
) -> None:
    """Delete a draft relation inside the active org and record an atomic audit event."""
    request_id = audit_service.resolve_request_id(raw_request_id)

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.CONFIRM_AND_PUBLISH_RIGHTS,
        )
        existing = repository.get_draft_relation_by_id(
            conn,
            org_id=org.id,
            relation_id=relation_id,
        )
        if existing is None:
            raise _draft_relation_not_found()

        deleted = repository.delete_draft_relation(
            conn,
            org_id=org.id,
            relation_id=relation_id,
        )
        if not deleted:
            raise _draft_relation_not_found()

        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.DRAFT_RELATION_DELETED,
            entity_type=AuditEntityType.DRAFT_RELATION,
            entity_id=existing.id,
            before=_draft_relation_snapshot(existing),
            after=None,
            request_id=request_id,
        )


def list_category_reviews(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
) -> CategoryReviewListResponse:
    """List saved mandatory review-checklist answers for an agreement in the active org."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        agreements_service.ensure_agreement_exists(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )
        reviews = repository.list_category_reviews(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )

    return CategoryReviewListResponse(items=[_category_review_response(item) for item in reviews])


def upsert_category_review(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
    category: TermCategory,
    body: CategoryReviewUpsertRequest,
    raw_request_id: str | None = None,
) -> CategoryReviewResponse:
    """Insert or update a mandatory review-checklist answer and audit it atomically."""
    request_id = audit_service.resolve_request_id(raw_request_id)
    review_id = uuid.uuid4()

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.CONFIRM_AND_PUBLISH_RIGHTS,
        )
        agreements_service.ensure_agreement_exists(conn, org_id=org.id, agreement_id=agreement_id)
        existing = repository.get_category_review(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
            category=category,
        )
        saved = repository.upsert_category_review(
            conn,
            review_id=review_id,
            org_id=org.id,
            agreement_id=agreement_id,
            category=category,
            state=body.state,
            note=body.note,
            reviewed_by=context.session.user_id,
            created_by=context.session.user_id,
        )
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.CATEGORY_REVIEW_UPDATED,
            entity_type=AuditEntityType.CATEGORY_REVIEW,
            entity_id=saved.id,
            before=_category_review_snapshot(existing) if existing is not None else None,
            after=_category_review_snapshot(saved),
            request_id=request_id,
        )

    return _category_review_response(saved)


__all__ = [
    "create_draft_relation",
    "create_draft_term",
    "delete_draft_relation",
    "list_category_reviews",
    "list_draft_relations",
    "list_draft_terms",
    "list_published_rights",
    "list_rights_versions",
    "publish_rights_version",
    "update_draft_term",
    "upsert_category_review",
]


_RIGHTS_VERSION_UNIQUE_CONSTRAINT = "uq_rights_versions_org_agreement_version"
_VALID_PUBLISHED_CATEGORY_STATES = frozenset({"present", "confirmed_absent", "unclear"})


def _require_category_state(
    category_states: dict[str, str],
    category: str,
) -> CategoryReviewState:
    raw = category_states.get(category)
    if raw not in _VALID_PUBLISHED_CATEGORY_STATES:
        raise ProblemError(
            status_code=500,
            code="corrupt_rights_version",
            title="Published rights version has missing or invalid category state",
        )
    return cast(CategoryReviewState, raw)


def _term_evidence_response(record: TermEvidenceRecord) -> TermEvidenceResponse:
    return TermEvidenceResponse(
        id=record.id,
        term_id=record.term_id,
        document_id=record.document_id,
        page_no=record.page_no,
        block_ids=record.block_ids,
        quote=record.quote,
        quote_verified=record.quote_verified,
        regions=record.regions,
        location_quality=cast(LocationQuality, record.location_quality),
        geometry_version=record.geometry_version,
        created_at=record.created_at,
        created_by=record.created_by,
    )


def _published_term_response(
    record: PublishedTermRecord,
    evidence: Sequence[TermEvidenceRecord],
) -> PublishedTermResponse:
    return PublishedTermResponse(
        id=record.id,
        rights_version_id=record.rights_version_id,
        term_key=record.term_key,
        category=cast(TermCategory, record.category),
        schema_version=record.schema_version,
        payload=record.payload,
        payload_hash=record.payload_hash,
        source_document_id=record.source_document_id,
        evidence=[_term_evidence_response(item) for item in evidence],
        created_at=record.created_at,
        created_by=record.created_by,
    )


def _term_relation_response(record: TermRelationRecord) -> TermRelationResponse:
    return TermRelationResponse(
        id=record.id,
        rights_version_id=record.rights_version_id,
        from_term_id=record.from_term_id,
        to_term_id=record.to_term_id,
        relation=cast(RelationKind, record.relation),
        effective_from=record.effective_from,
        created_at=record.created_at,
        created_by=record.created_by,
    )


def _rights_version_response(
    version: repository.RightsVersionRecord,
    terms: Sequence[PublishedTermRecord],
    relations: Sequence[TermRelationRecord],
    evidence_by_term: dict[uuid.UUID, list[TermEvidenceRecord]],
) -> RightsVersionResponse:
    typed_states: dict[TermCategory, CategoryReviewState] = {
        cast(TermCategory, cat): _require_category_state(version.category_states, cat)
        for cat in sorted(version.category_states)
    }
    return RightsVersionResponse(
        id=version.id,
        org_id=version.org_id,
        agreement_id=version.agreement_id,
        version_no=version.version_no,
        category_states=typed_states,
        reviewed_document_ids=[uuid.UUID(item) for item in version.reviewed_document_ids],
        terminated_effective_on=version.terminated_effective_on,
        published_by=version.published_by,
        published_at=version.published_at,
        created_at=version.created_at,
        created_by=version.created_by,
        terms=[_published_term_response(t, evidence_by_term.get(t.id, [])) for t in terms],
        relations=[_term_relation_response(r) for r in relations],
    )


def publish_rights_version(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
    body: PublishRightsRequest,
    raw_request_id: str | None = None,
) -> RightsVersionResponse:
    """Atomically validate all Section 16 gates and publish an immutable rights version."""
    request_id = audit_service.resolve_request_id(raw_request_id)
    rights_version_id = uuid.uuid4()

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        # Strict lock hierarchy: organizations -> agreements -> draft_terms (id ASC) -> children.
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.CONFIRM_AND_PUBLISH_RIGHTS,
        )
        agreements_service.lock_agreement_for_publish(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
        )
        locked_drafts = repository.list_draft_terms(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
            for_update=True,
        )

        if body.expected_term_versions is not None:
            current_versions = {term.id: term.row_version for term in locked_drafts}
            if body.expected_term_versions != current_versions:
                raise ProblemError(
                    status_code=409,
                    code="row_version_conflict",
                    title="Draft terms changed concurrently; reload and retry",
                )

        draft_term_ids = [term.id for term in locked_drafts]
        locked_evidence = repository.list_draft_evidence_for_terms(
            conn,
            org_id=org.id,
            draft_term_ids=draft_term_ids,
            for_update=True,
        )
        # Organization/agreement locks serialize draft-relation mutations; draft_relations
        # intentionally has no UPDATE grant for licentra_app (SELECT FOR UPDATE requires UPDATE).
        locked_relations = repository.list_draft_relations(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
            for_update=False,
        )
        locked_reviews = repository.list_category_reviews(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
            for_update=True,
        )

        evidence_by_draft_id: dict[uuid.UUID, list[DraftEvidenceRecord]] = defaultdict(list)
        for ev in locked_evidence:
            evidence_by_draft_id[ev.draft_term_id].append(ev)

        # Enforce same-agreement document ownership for every active term and its evidence.
        referenced_doc_ids: set[uuid.UUID] = set()
        for term in locked_drafts:
            if term.review_status == "rejected":
                continue
            referenced_doc_ids.add(term.document_id)
            for ev in evidence_by_draft_id.get(term.id, ()):
                referenced_doc_ids.add(ev.document_id)
        for doc_id in sorted(referenced_doc_ids, key=str):
            agreements_service.ensure_document_in_agreement(
                conn,
                org_id=org.id,
                agreement_id=agreement_id,
                document_id=doc_id,
            )

        plan_result = publish_rules.build_publication_plan(
            draft_terms=[
                publish_rules.DraftTermSnapshot(
                    id=t.id,
                    document_id=t.document_id,
                    term_key=t.term_key,
                    category=t.category,
                    schema_version=t.schema_version,
                    payload=t.payload,
                    review_status=t.review_status,
                    flags=t.flags,
                )
                for t in locked_drafts
            ],
            evidence_by_term={
                term_id: [
                    publish_rules.DraftEvidenceSnapshot(
                        document_id=ev.document_id,
                        page_no=ev.page_no,
                        block_ids=ev.block_ids,
                        quote=ev.quote,
                        quote_verified=ev.quote_verified,
                        regions=ev.regions,
                        location_quality=ev.location_quality,
                        geometry_version=ev.geometry_version,
                    )
                    for ev in evs
                ]
                for term_id, evs in evidence_by_draft_id.items()
            },
            draft_relations=[
                publish_rules.DraftRelationSnapshot(
                    from_term_key=r.from_term_key,
                    to_term_key=r.to_term_key,
                    relation=r.relation,
                    effective_from=r.effective_from,
                )
                for r in locked_relations
            ],
            category_reviews=[
                publish_rules.CategoryReviewSnapshot(category=cr.category, state=cr.state)
                for cr in locked_reviews
            ],
        )
        if not isinstance(plan_result, publish_rules.PublicationPlan):
            raise ProblemError(
                status_code=422,
                code="publish_validation_failed",
                title="Agreement is not ready to publish",
                detail=f"{len(plan_result)} publication gate check(s) failed.",
                errors=[err.as_dict() for err in plan_result],
            )

        next_version_no = repository.get_next_rights_version_no(
            conn,
            org_id=org.id,
            agreement_id=agreement_id,
        )
        try:
            created_version = repository.insert_rights_version(
                conn,
                rights_version_id=rights_version_id,
                org_id=org.id,
                agreement_id=agreement_id,
                version_no=next_version_no,
                category_states=plan_result.category_states,
                reviewed_document_ids=plan_result.reviewed_document_ids,
                terminated_effective_on=body.terminated_effective_on,
                published_by=context.session.user_id,
                created_by=context.session.user_id,
            )
        except IntegrityError as exc:
            if _is_unique_violation(exc, _RIGHTS_VERSION_UNIQUE_CONSTRAINT):
                raise ProblemError(
                    status_code=409,
                    code="duplicate_version",
                    title="A rights version with this version number already exists",
                ) from exc
            raise

        term_id_by_key: dict[str, uuid.UUID] = {}
        term_rows: list[dict[str, Any]] = []
        evidence_rows: list[dict[str, Any]] = []
        for planned_term in plan_result.terms:
            published_term_id = uuid.uuid4()
            term_id_by_key[planned_term.term_key] = published_term_id
            term_rows.append(
                {
                    "id": published_term_id,
                    "org_id": org.id,
                    "rights_version_id": created_version.id,
                    "term_key": planned_term.term_key,
                    "category": planned_term.category,
                    "payload": planned_term.payload,
                    "payload_hash": planned_term.payload_hash,
                    "schema_version": planned_term.schema_version,
                    "source_document_id": planned_term.source_document_id,
                    "created_by": context.session.user_id,
                }
            )
            for planned_ev in planned_term.evidence:
                evidence_rows.append(
                    {
                        "id": uuid.uuid4(),
                        "org_id": org.id,
                        "term_id": published_term_id,
                        "document_id": planned_ev.document_id,
                        "page_no": planned_ev.page_no,
                        "block_ids": list(planned_ev.block_ids),
                        "quote": planned_ev.quote,
                        "quote_verified": planned_ev.quote_verified,
                        "regions": list(planned_ev.regions),
                        "location_quality": planned_ev.location_quality,
                        "geometry_version": planned_ev.geometry_version,
                        "created_by": context.session.user_id,
                    }
                )

        created_terms = repository.insert_published_terms(conn, rows=term_rows)
        created_evidence = repository.insert_term_evidence_rows(conn, rows=evidence_rows)

        relation_rows = [
            {
                "id": uuid.uuid4(),
                "org_id": org.id,
                "rights_version_id": created_version.id,
                "from_term_id": term_id_by_key[rel.from_term_key],
                "to_term_id": term_id_by_key[rel.to_term_key],
                "relation": rel.relation,
                "effective_from": rel.effective_from,
                "created_by": context.session.user_id,
            }
            for rel in plan_result.relations
        ]
        created_relations = repository.insert_term_relations(conn, rows=relation_rows)

        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.RIGHTS_VERSION_PUBLISHED,
            entity_type=AuditEntityType.RIGHTS_VERSION,
            entity_id=created_version.id,
            before=None,
            after={
                "rights_version_id": created_version.id,
                "agreement_id": agreement_id,
                "version_no": created_version.version_no,
                "category_states": dict(created_version.category_states),
                "reviewed_document_ids": list(created_version.reviewed_document_ids),
                "terminated_effective_on": created_version.terminated_effective_on,
                "term_count": len(created_terms),
                "relation_count": len(created_relations),
                "evidence_count": len(created_evidence),
            },
            request_id=request_id,
        )

    evidence_by_term: dict[uuid.UUID, list[TermEvidenceRecord]] = defaultdict(list)
    for ev_rec in created_evidence:
        evidence_by_term[ev_rec.term_id].append(ev_rec)

    ordered_terms = sorted(created_terms, key=lambda t: (t.category, t.term_key, str(t.id)))
    ordered_relations = sorted(
        created_relations,
        key=lambda r: (r.relation, str(r.from_term_id), str(r.to_term_id), str(r.id)),
    )
    return _rights_version_response(
        created_version,
        ordered_terms,
        ordered_relations,
        evidence_by_term,
    )


def list_rights_versions(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
) -> RightsVersionListResponse:
    """List immutable published rights versions for an agreement (newest first)."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        agreements_service.ensure_agreement_exists(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )
        versions = repository.list_rights_versions(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )
        version_ids = [v.id for v in versions]
        terms = repository.list_published_terms_for_versions(
            conn,
            org_id=context.org.id,
            rights_version_ids=version_ids,
        )
        relations = repository.list_published_relations_for_versions(
            conn,
            org_id=context.org.id,
            rights_version_ids=version_ids,
        )
        evidence_rows = repository.list_term_evidence_for_terms(
            conn,
            org_id=context.org.id,
            term_ids=[t.id for t in terms],
        )

    terms_by_version: dict[uuid.UUID, list[PublishedTermRecord]] = defaultdict(list)
    for term in terms:
        terms_by_version[term.rights_version_id].append(term)
    relations_by_version: dict[uuid.UUID, list[TermRelationRecord]] = defaultdict(list)
    for rel in relations:
        relations_by_version[rel.rights_version_id].append(rel)
    evidence_by_term: dict[uuid.UUID, list[TermEvidenceRecord]] = defaultdict(list)
    for ev in evidence_rows:
        evidence_by_term[ev.term_id].append(ev)

    return RightsVersionListResponse(
        items=[
            _rights_version_response(
                version,
                terms_by_version.get(version.id, []),
                relations_by_version.get(version.id, []),
                evidence_by_term,
            )
            for version in versions
        ]
    )


def list_published_rights(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID | None = None,
    category: TermCategory | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> PublishedRightsListResponse:
    """List effective terms from each agreement's latest published version with category state."""
    resolved_limit = normalize_limit(limit)
    decoded_cursor = decode_cursor(cursor) if cursor is not None else None

    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        rows = repository.list_latest_published_rights(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
            category=category,
            cursor=decoded_cursor,
            limit=resolved_limit,
        )
        evidence_rows = repository.list_term_evidence_for_terms(
            conn,
            org_id=context.org.id,
            term_ids=[row.term.id for row in rows],
        )

    evidence_by_term: dict[uuid.UUID, list[TermEvidenceRecord]] = defaultdict(list)
    for ev in evidence_rows:
        evidence_by_term[ev.term_id].append(ev)

    def _serialize(row: LatestPublishedRightRow) -> PublishedRightItemResponse:
        # Never infer or default an unclear/missing category state to permission.
        cat_state = _require_category_state(row.category_states, row.term.category)
        return PublishedRightItemResponse(
            id=row.term.id,
            rights_version_id=row.term.rights_version_id,
            agreement_id=row.agreement_id,
            version_no=row.version_no,
            term_key=row.term.term_key,
            category=cast(TermCategory, row.term.category),
            category_state=cat_state,
            payload=row.term.payload,
            payload_hash=row.term.payload_hash,
            schema_version=row.term.schema_version,
            source_document_id=row.term.source_document_id,
            terminated_effective_on=row.terminated_effective_on,
            published_at=row.published_at,
            evidence=[_term_evidence_response(ev) for ev in evidence_by_term.get(row.term.id, [])],
            created_at=row.term.created_at,
        )

    return build_cursor_page(
        rows,
        limit=resolved_limit,
        key_fn=lambda row: (row.term.created_at, row.term.id),
        serialize=_serialize,
    )
