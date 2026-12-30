import uuid
from typing import Any

from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.core.errors import ProblemError
from app.core.pagination import (
    DEFAULT_PAGE_LIMIT,
    CursorPage,
    build_cursor_page,
    decode_cursor,
    normalize_limit,
)
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.agreements import repository
from app.modules.agreements.pdf_validate import ValidatedPdf
from app.modules.agreements.repository import AgreementRecord, DocumentRecord
from app.modules.agreements.schemas import (
    AgreementCreateRequest,
    AgreementResponse,
    AgreementStatus,
    DocumentKind,
    DocumentProcessingStatus,
    DocumentResponse,
)
from app.modules.audit import service as audit_service
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import service as catalog_service
from app.modules.identity import service as identity_service
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext
from app.storage.base import (
    ObjectNotFoundError,
    StorageAdapter,
    StorageError,
    build_document_storage_key,
)


def _agreement_response(record: AgreementRecord) -> AgreementResponse:
    return AgreementResponse(
        id=record.id,
        org_id=record.org_id,
        brand_id=record.brand_id,
        creator_id=record.creator_id,
        campaign_id=record.campaign_id,
        title=record.title,
        signed_on=record.signed_on,
        timezone=record.timezone,
        status=AgreementStatus(record.status),
        created_at=record.created_at,
        updated_at=record.updated_at,
        created_by=record.created_by,
    )


def _agreement_snapshot(record: AgreementRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "brand_id": record.brand_id,
        "creator_id": record.creator_id,
        "campaign_id": record.campaign_id,
        "title": record.title,
        "signed_on": record.signed_on,
        "timezone": record.timezone,
        "status": record.status,
    }


def _agreement_not_found() -> ProblemError:
    return ProblemError(
        status_code=404,
        code="agreement_not_found",
        title="Agreement not found",
    )


def ensure_agreement_exists(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> None:
    """Verify ``agreement_id`` exists in ``org_id`` on the caller's open connection."""
    if repository.get_agreement_by_id(conn, org_id=org_id, agreement_id=agreement_id) is None:
        raise _agreement_not_found()


def list_agreements(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> CursorPage[AgreementResponse]:
    """List paginated agreement records for the caller's active organization."""
    resolved_limit = normalize_limit(limit)
    decoded_cursor = decode_cursor(cursor) if cursor is not None else None
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        rows = repository.list_agreements(
            conn,
            org_id=context.org.id,
            cursor=decoded_cursor,
            limit=resolved_limit,
        )
    return build_cursor_page(
        rows,
        limit=resolved_limit,
        key_fn=lambda rec: (rec.created_at, rec.id),
        serialize=_agreement_response,
    )


def get_agreement(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    agreement_id: uuid.UUID,
) -> AgreementResponse:
    """Retrieve one agreement record inside the caller's active organization."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        record = repository.get_agreement_by_id(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )
    if record is None:
        raise _agreement_not_found()
    return _agreement_response(record)


def create_agreement(
    engine: Engine,
    context: ActiveOrgContext,
    payload: AgreementCreateRequest,
    *,
    raw_request_id: str | None = None,
) -> AgreementResponse:
    """Create an agreement metadata record and its audit event atomically."""
    request_id = audit_service.resolve_request_id(raw_request_id)
    agreement_id = uuid.uuid4()

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        catalog_service.ensure_brand_exists(conn, org_id=org.id, brand_id=payload.brand_id)
        catalog_service.ensure_creator_exists(conn, org_id=org.id, creator_id=payload.creator_id)
        if payload.campaign_id is not None:
            catalog_service.ensure_campaign_exists(
                conn, org_id=org.id, campaign_id=payload.campaign_id
            )

        created = repository.insert_agreement(
            conn,
            agreement_id=agreement_id,
            org_id=org.id,
            brand_id=payload.brand_id,
            creator_id=payload.creator_id,
            campaign_id=payload.campaign_id,
            title=payload.title,
            signed_on=payload.signed_on,
            timezone=payload.timezone,
            status=payload.status.value,
            created_by=context.session.user_id,
        )
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.AGREEMENT_CREATED,
            entity_type=AuditEntityType.AGREEMENT,
            entity_id=created.id,
            before=None,
            after=_agreement_snapshot(created),
            request_id=request_id,
        )

    return _agreement_response(created)


def _document_response(record: DocumentRecord) -> DocumentResponse:
    return DocumentResponse(
        id=record.id,
        org_id=record.org_id,
        agreement_id=record.agreement_id,
        kind=DocumentKind(record.kind),
        version_no=record.version_no,
        sha256=record.sha256,
        page_count=record.page_count,
        processing_status=DocumentProcessingStatus(record.processing_status),
        created_at=record.created_at,
        created_by=record.created_by,
    )


def _document_snapshot(record: DocumentRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "agreement_id": record.agreement_id,
        "kind": record.kind,
        "version_no": record.version_no,
        "sha256": record.sha256,
        "page_count": record.page_count,
        "processing_status": record.processing_status,
    }


def _document_not_found() -> ProblemError:
    return ProblemError(
        status_code=404,
        code="document_not_found",
        title="Document not found",
    )


def _duplicate_document() -> ProblemError:
    return ProblemError(
        status_code=409,
        code="duplicate_document",
        title="This PDF document has already been uploaded for this agreement",
    )


def _is_unique_violation(exc: IntegrityError, constraint_name: str) -> bool:
    orig = exc.orig
    if not isinstance(orig, UniqueViolation):
        return False
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) == constraint_name


def _best_effort_delete(storage: StorageAdapter, storage_key: str) -> None:
    try:
        storage.delete(storage_key)
    except StorageError:
        pass


def upload_document(
    engine: Engine,
    context: ActiveOrgContext,
    storage: StorageAdapter,
    *,
    agreement_id: uuid.UUID,
    kind: DocumentKind,
    validated_pdf: ValidatedPdf,
    uploads_enabled: bool,
    raw_request_id: str | None = None,
) -> DocumentResponse:
    """Persist a pre-validated PDF, document row, and audit event safely.

    PDF validation runs before this function is called so no database transaction
    is held open while parsing untrusted bytes.
    """
    if not uploads_enabled:
        raise ProblemError(
            status_code=403,
            code="uploads_disabled",
            title="Document uploads are disabled",
        )

    request_id = audit_service.resolve_request_id(raw_request_id)
    document_id = uuid.uuid4()
    storage_key: str | None = None
    stored = False

    try:
        with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
            org, _actor_role = identity_service.lock_org_and_authorize(
                conn,
                context,
                Action.UPLOAD_AGREEMENTS,
            )
            agreement = repository.get_agreement_for_update(
                conn,
                org_id=org.id,
                agreement_id=agreement_id,
            )
            if agreement is None:
                raise _agreement_not_found()

            existing = repository.get_document_by_agreement_sha256(
                conn,
                org_id=org.id,
                agreement_id=agreement.id,
                sha256=validated_pdf.sha256,
            )
            if existing is not None:
                raise _duplicate_document()

            version_no = repository.next_document_version(
                conn,
                org_id=org.id,
                agreement_id=agreement.id,
            )
            storage_key = build_document_storage_key(org.id, agreement.id, document_id)
            try:
                storage.put_bytes(
                    storage_key,
                    validated_pdf.data,
                    content_type="application/pdf",
                )
            except StorageError as exc:
                raise ProblemError(
                    status_code=503,
                    code="storage_unavailable",
                    title="Document storage is unavailable",
                ) from exc
            stored = True

            created = repository.insert_document(
                conn,
                document_id=document_id,
                org_id=org.id,
                agreement_id=agreement.id,
                kind=kind.value,
                version_no=version_no,
                sha256=validated_pdf.sha256,
                storage_key=storage_key,
                page_count=validated_pdf.page_count,
                processing_status=DocumentProcessingStatus.UPLOADED.value,
                created_by=context.session.user_id,
            )
            audit_service.record_event(
                conn,
                org_id=org.id,
                actor_id=context.session.user_id,
                action=AuditAction.DOCUMENT_UPLOADED,
                entity_type=AuditEntityType.DOCUMENT,
                entity_id=created.id,
                before=None,
                after=_document_snapshot(created),
                request_id=request_id,
            )
    except IntegrityError as exc:
        if stored and storage_key is not None:
            _best_effort_delete(storage, storage_key)
        if _is_unique_violation(exc, "uq_documents_org_agreement_sha256"):
            raise _duplicate_document() from None
        if _is_unique_violation(exc, "uq_documents_org_agreement_version"):
            raise ProblemError(
                status_code=409,
                code="document_version_conflict",
                title="Document version conflict; please retry",
            ) from None
        raise ProblemError(
            status_code=500,
            code="internal_error",
            title="Document could not be saved",
        ) from None
    except BaseException:
        if stored and storage_key is not None:
            _best_effort_delete(storage, storage_key)
        raise

    return _document_response(created)


def get_document(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    document_id: uuid.UUID,
) -> DocumentResponse:
    """Retrieve one document's metadata inside the caller's active organization."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        record = repository.get_document_by_id(
            conn,
            org_id=context.org.id,
            document_id=document_id,
        )
    if record is None:
        raise _document_not_found()
    return _document_response(record)


def get_document_file(
    engine: Engine,
    context: ActiveOrgContext,
    storage: StorageAdapter,
    *,
    document_id: uuid.UUID,
) -> bytes:
    """Retrieve private PDF bytes for a tenant-scoped document."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        record = repository.get_document_by_id(
            conn,
            org_id=context.org.id,
            document_id=document_id,
        )
    if record is None:
        raise _document_not_found()
    try:
        return storage.get_bytes(record.storage_key)
    except ObjectNotFoundError:
        raise ProblemError(
            status_code=404,
            code="document_file_not_found",
            title="Document file not found",
        ) from None
    except StorageError as exc:
        raise ProblemError(
            status_code=503,
            code="storage_unavailable",
            title="Document storage is unavailable",
        ) from exc
