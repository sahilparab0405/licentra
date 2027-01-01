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
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.agreements import service as agreements_service
from app.modules.audit import service as audit_service
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.identity import service as identity_service
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext
from app.modules.rights import evidence as evidence_verifier
from app.modules.rights import repository
from app.modules.rights.repository import (
    CategoryReviewRecord,
    DraftEvidenceRecord,
    DraftRelationRecord,
    DraftTermRecord,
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
    TermCategory,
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
    "update_draft_term",
    "upsert_category_review",
]
