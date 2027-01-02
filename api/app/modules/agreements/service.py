import base64
import binascii
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.core import idempotency
from app.core.errors import ProblemError
from app.core.pagination import (
    DEFAULT_PAGE_LIMIT,
    CursorPage,
    build_cursor_page,
    decode_cursor,
    normalize_limit,
)
from app.core.tenancy import tenant_begin, tenant_connect
from app.jobs import queue as job_queue
from app.jobs.schemas import JobStatus
from app.jobs.worker import EmbeddedJobWorker
from app.modules.agreements import repository
from app.modules.agreements.pdf_validate import ValidatedPdf
from app.modules.agreements.processor import PROCESS_DOCUMENT_JOB_TYPE, document_job_dedupe_key
from app.modules.agreements.repository import (
    AgreementRecord,
    DocumentPageRecord,
    DocumentRecord,
    TextBlockRecord,
)
from app.modules.agreements.schemas import (
    AgreementCreateRequest,
    AgreementResponse,
    AgreementStatus,
    CropBoxResponse,
    DocumentExtractResponse,
    DocumentKind,
    DocumentPageListResponse,
    DocumentPageResponse,
    DocumentProcessingStatus,
    DocumentResponse,
    DocumentUploadResponse,
    RectResponse,
    TextBlockResponse,
    WordBoxResponse,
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


@dataclass(frozen=True, slots=True)
class PageEvidenceContext:
    """Stored page metadata and ordered block texts for server-side quote verification."""

    page_no: int
    text_source: str
    geometry_version: str
    block_texts: tuple[str, ...]


def ensure_agreement_exists(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> None:
    """Verify ``agreement_id`` exists in ``org_id`` on the caller's open connection."""
    if repository.get_agreement_by_id(conn, org_id=org_id, agreement_id=agreement_id) is None:
        raise _agreement_not_found()


def lock_agreement_for_publish(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> AgreementRecord:
    """Lock and return ``agreement_id`` in ``org_id`` to serialize version publication."""
    record = repository.get_agreement_for_update(
        conn,
        org_id=org_id,
        agreement_id=agreement_id,
    )
    if record is None:
        raise _agreement_not_found()
    return record


def ensure_document_in_agreement(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    document_id: uuid.UUID,
) -> None:
    """Verify ``document_id`` exists in ``org_id`` and belongs to ``agreement_id``."""
    doc = repository.get_document_by_id(conn, org_id=org_id, document_id=document_id)
    if doc is None or doc.agreement_id != agreement_id:
        raise _document_not_found()


def get_page_evidence_context(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    document_id: uuid.UUID,
    page_no: int,
) -> PageEvidenceContext | None:
    """Load stored page geometry metadata and ordered block texts for ``page_no``."""
    pages = repository.list_document_pages(conn, org_id=org_id, document_id=document_id)
    page = next((p for p in pages if p.page_no == page_no), None)
    if page is None:
        return None
    blocks = repository.list_document_blocks(
        conn,
        org_id=org_id,
        document_id=document_id,
        page_no=page_no,
        limit=10_000,
    )
    return PageEvidenceContext(
        page_no=page.page_no,
        text_source=page.text_source,
        geometry_version=page.geometry_version,
        block_texts=tuple(block.text for block in blocks),
    )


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


logger = logging.getLogger("licentra.agreements.service")
_MAX_BLOCK_CURSOR_LENGTH = 256


def _safe_wake_worker(worker: EmbeddedJobWorker | None) -> None:
    if worker is None:
        return
    try:
        worker.wake()
    except Exception as exc:
        logger.warning("worker_wake_failed error_type=%s", type(exc).__name__)


def _encode_block_cursor(page_no: int, ordinal: int) -> str:
    raw = json.dumps({"p": page_no, "o": ordinal}, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_block_cursor(raw: str) -> tuple[int, int]:
    invalid = ProblemError(
        status_code=400,
        code="invalid_cursor",
        title="Invalid pagination cursor",
    )
    if not raw or len(raw) > _MAX_BLOCK_CURSOR_LENGTH or raw != raw.strip():
        raise invalid
    padded = raw + ("=" * ((-len(raw)) % 4))
    try:
        decoded = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
        parsed: Any = json.loads(decoded.decode("utf-8"))
    except (UnicodeEncodeError, UnicodeDecodeError, binascii.Error, ValueError):
        raise invalid from None
    if not isinstance(parsed, dict) or set(parsed.keys()) != {"p", "o"}:
        raise invalid
    page_no = parsed["p"]
    ordinal = parsed["o"]
    if (
        isinstance(page_no, bool)
        or not isinstance(page_no, int)
        or page_no < 1
        or isinstance(ordinal, bool)
        or not isinstance(ordinal, int)
        or ordinal < 1
    ):
        raise invalid
    return (page_no, ordinal)


def _page_response(record: DocumentPageRecord) -> DocumentPageResponse:
    return DocumentPageResponse(
        id=record.id,
        document_id=record.document_id,
        page_no=record.page_no,
        width_pt=record.width_pt,
        height_pt=record.height_pt,
        rotation=record.rotation,
        crop_box=CropBoxResponse(**record.crop_box),
        text_source=record.text_source,
        geometry_version=record.geometry_version,
        created_at=record.created_at,
    )


def _block_response(record: TextBlockRecord) -> TextBlockResponse:
    words = [
        WordBoxResponse(
            text=str(w["text"]),
            x0=float(w["x0"]),  # type: ignore[arg-type]
            y0=float(w["y0"]),  # type: ignore[arg-type]
            x1=float(w["x1"]),  # type: ignore[arg-type]
            y1=float(w["y1"]),  # type: ignore[arg-type]
        )
        for w in record.words
    ]
    return TextBlockResponse(
        id=record.id,
        document_id=record.document_id,
        page_no=record.page_no,
        ordinal=record.ordinal,
        block_key=record.block_key,
        section_label=record.section_label,
        text=record.text,
        words=words,
        bbox=RectResponse(**record.bbox) if record.bbox is not None else None,
        created_at=record.created_at,
    )


_UPLOAD_DOCUMENT_IDEMPOTENCY_ROUTE = "POST /api/v1/agreements/{agreement_id}/documents"


@dataclass(frozen=True, slots=True)
class UploadDocumentResult:
    """Result of ``upload_document_with_idempotency`` carrying replay status."""

    body: DocumentUploadResponse
    replayed: bool


def _upload_body_hash(
    *,
    agreement_id: uuid.UUID,
    kind: DocumentKind,
    validated_pdf: ValidatedPdf,
) -> str:
    return idempotency.compute_request_body_hash(
        {
            "agreement_id": str(agreement_id),
            "kind": kind.value,
            "sha256": validated_pdf.sha256,
            "size_bytes": len(validated_pdf.data),
        }
    )


def _replay_upload_response(record: idempotency.IdempotencyRecord) -> DocumentUploadResponse:
    return DocumentUploadResponse.model_validate(record.response_body)


def upload_document_with_idempotency(
    engine: Engine,
    context: ActiveOrgContext,
    storage: StorageAdapter,
    *,
    agreement_id: uuid.UUID,
    kind: DocumentKind,
    validated_pdf: ValidatedPdf,
    uploads_enabled: bool,
    job_worker: EmbeddedJobWorker | None = None,
    raw_request_id: str | None = None,
    idempotency_key: str | None = None,
) -> UploadDocumentResult:
    """Persist a pre-validated PDF with optional tenant-scoped ``Idempotency-Key`` support.

    Preserves the established ``organizations`` -> ``agreements`` lock ordering and
    avoids holding database locks during PDF validation, storage uploads, or storage
    cleanup. Cleanup deletes only this attempt's own fresh UUID4 object after the
    enclosing transaction has exited/rolled back definitively.
    """
    if not uploads_enabled:
        raise ProblemError(
            status_code=403,
            code="uploads_disabled",
            title="Document uploads are disabled",
        )

    parsed_key = idempotency.parse_idempotency_key(idempotency_key)
    body_hash = (
        _upload_body_hash(
            agreement_id=agreement_id,
            kind=kind,
            validated_pdf=validated_pdf,
        )
        if parsed_key is not None
        else ""
    )
    request_id = audit_service.resolve_request_id(raw_request_id)

    # Short read-only preflight before touching storage.
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        if parsed_key is not None:
            preflight_idem = idempotency.get_idempotency_record(
                conn,
                org_id=context.org.id,
                key=parsed_key,
                route=_UPLOAD_DOCUMENT_IDEMPOTENCY_ROUTE,
            )
            if preflight_idem is not None:
                idempotency.verify_replay_hash(preflight_idem, body_hash=body_hash)
                return UploadDocumentResult(
                    body=_replay_upload_response(preflight_idem),
                    replayed=True,
                )

        preflight_agreement = repository.get_agreement_by_id(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
        )
        if preflight_agreement is None:
            raise _agreement_not_found()
        preflight_existing = repository.get_document_by_agreement_sha256(
            conn,
            org_id=context.org.id,
            agreement_id=agreement_id,
            sha256=validated_pdf.sha256,
        )
        if preflight_existing is not None:
            raise _duplicate_document()

    # Upload to private storage OUTSIDE any database transaction using a fresh UUID4 key.
    document_id = uuid.uuid4()
    storage_key = build_document_storage_key(context.org.id, agreement_id, document_id)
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
    definitive_rollback = False
    committed = False
    race_winner: tuple[idempotency.IdempotencyRecord, bool] | None = None
    upload_response: DocumentUploadResponse | None = None

    try:
        with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
            try:
                org, _actor_role = identity_service.lock_org_and_authorize(
                    conn,
                    context,
                    Action.UPLOAD_AGREEMENTS,
                )
                if parsed_key is not None:
                    existing_idem = idempotency.get_idempotency_record(
                        conn,
                        org_id=org.id,
                        key=parsed_key,
                        route=_UPLOAD_DOCUMENT_IDEMPOTENCY_ROUTE,
                    )
                    if existing_idem is not None:
                        # Capture winner outcome and exit tx before deleting our unused object.
                        race_winner = (existing_idem, existing_idem.body_hash == body_hash)
                        definitive_rollback = True
                if race_winner is None:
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
                    enqueue = job_queue.enqueue_job(
                        conn,
                        org_id=org.id,
                        job_type=PROCESS_DOCUMENT_JOB_TYPE,
                        payload={"document_id": str(created.id)},
                        dedupe_key=document_job_dedupe_key(created.id),
                        created_by=context.session.user_id,
                    )
                    doc_resp = _document_response(created)
                    upload_response = DocumentUploadResponse(
                        **doc_resp.model_dump(),
                        job_id=enqueue.job_id,
                    )
                    if parsed_key is not None:
                        idempotency.insert_idempotency_record(
                            conn,
                            org_id=org.id,
                            key=parsed_key,
                            route=_UPLOAD_DOCUMENT_IDEMPOTENCY_ROUTE,
                            body_hash=body_hash,
                            response_status=202,
                            response_body=upload_response.model_dump(mode="json"),
                            created_by=context.session.user_id,
                        )
            except BaseException:
                # Exception occurred inside the transaction body before COMMIT was attempted.
                definitive_rollback = True
                raise
        if race_winner is None:
            committed = True
    except IntegrityError as exc:
        if stored and definitive_rollback and not committed:
            _best_effort_delete(storage, storage_key)
        if _is_unique_violation(exc, idempotency.IDEMPOTENCY_UNIQUE_CONSTRAINT):
            raise idempotency.idempotency_key_conflict() from None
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
        if stored and definitive_rollback and not committed:
            _best_effort_delete(storage, storage_key)
        raise

    # All database locks have been released before handling race-loser cleanup.
    if race_winner is not None:
        winner_record, hash_matches = race_winner
        if stored and definitive_rollback and not committed:
            _best_effort_delete(storage, storage_key)
        if not hash_matches:
            raise idempotency.idempotency_key_conflict()
        return UploadDocumentResult(
            body=_replay_upload_response(winner_record),
            replayed=True,
        )

    assert upload_response is not None
    _safe_wake_worker(job_worker)
    return UploadDocumentResult(body=upload_response, replayed=False)


def upload_document(
    engine: Engine,
    context: ActiveOrgContext,
    storage: StorageAdapter,
    *,
    agreement_id: uuid.UUID,
    kind: DocumentKind,
    validated_pdf: ValidatedPdf,
    uploads_enabled: bool,
    job_worker: EmbeddedJobWorker | None = None,
    raw_request_id: str | None = None,
    idempotency_key: str | None = None,
) -> DocumentUploadResponse:
    """Backward-compatible wrapper returning only the ``DocumentUploadResponse`` body."""
    return upload_document_with_idempotency(
        engine,
        context,
        storage,
        agreement_id=agreement_id,
        kind=kind,
        validated_pdf=validated_pdf,
        uploads_enabled=uploads_enabled,
        job_worker=job_worker,
        raw_request_id=raw_request_id,
        idempotency_key=idempotency_key,
    ).body


def request_document_extraction(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    document_id: uuid.UUID,
    job_worker: EmbeddedJobWorker | None = None,
) -> DocumentExtractResponse:
    """Start or retry ``process_document`` for an active-org document (D2, D3, D4)."""
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.UPLOAD_AGREEMENTS,
        )
        record = repository.get_document_for_update(
            conn,
            org_id=org.id,
            document_id=document_id,
        )
        if record is None:
            raise _document_not_found()
        enqueue = job_queue.enqueue_job(
            conn,
            org_id=org.id,
            job_type=PROCESS_DOCUMENT_JOB_TYPE,
            payload={"document_id": str(record.id)},
            dedupe_key=document_job_dedupe_key(record.id),
            created_by=context.session.user_id,
        )
        if enqueue.created:
            repository.update_document_processing_status(
                conn,
                org_id=org.id,
                document_id=record.id,
                processing_status=DocumentProcessingStatus.UPLOADED.value,
            )

    if enqueue.created:
        _safe_wake_worker(job_worker)
    return DocumentExtractResponse(
        document_id=record.id,
        job_id=enqueue.job_id,
        created=enqueue.created,
    )


def list_document_pages(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    document_id: uuid.UUID,
) -> DocumentPageListResponse:
    """List physical page geometry rows for an active-org document."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        doc = repository.get_document_by_id(conn, org_id=context.org.id, document_id=document_id)
        if doc is None:
            raise _document_not_found()
        rows = repository.list_document_pages(
            conn,
            org_id=context.org.id,
            document_id=document_id,
        )
    return DocumentPageListResponse(items=[_page_response(r) for r in rows])


def list_document_blocks(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    document_id: uuid.UUID,
    page_no: int | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> CursorPage[TextBlockResponse]:
    """List cursor-paginated text blocks in reading order ``(page_no, ordinal)`` (D5)."""
    resolved_limit = normalize_limit(limit)
    after = _decode_block_cursor(cursor) if cursor is not None else None
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        doc = repository.get_document_by_id(conn, org_id=context.org.id, document_id=document_id)
        if doc is None:
            raise _document_not_found()
        rows = repository.list_document_blocks(
            conn,
            org_id=context.org.id,
            document_id=document_id,
            page_no=page_no,
            after=after,
            limit=resolved_limit,
        )
    has_more = len(rows) > resolved_limit
    page_rows = rows[:resolved_limit]
    next_cursor: str | None = None
    if has_more and page_rows:
        last = page_rows[-1]
        next_cursor = _encode_block_cursor(last.page_no, last.ordinal)
    return CursorPage[TextBlockResponse](
        items=[_block_response(r) for r in page_rows],
        next_cursor=next_cursor,
    )


def get_document(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    document_id: uuid.UUID,
) -> DocumentResponse:
    """Retrieve one document's metadata with read-time failed-job reconciliation (Option B-2)."""
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        record = repository.get_document_by_id(
            conn,
            org_id=context.org.id,
            document_id=document_id,
        )
        if record is None:
            raise _document_not_found()
        latest_job = None
        if record.processing_status in (
            DocumentProcessingStatus.UPLOADED.value,
            DocumentProcessingStatus.PROCESSING.value,
        ):
            latest_job = job_queue.get_latest_job_by_dedupe_key(
                conn,
                org_id=context.org.id,
                job_type=PROCESS_DOCUMENT_JOB_TYPE,
                dedupe_key=document_job_dedupe_key(record.id),
            )
    resp = _document_response(record)
    if latest_job is not None and latest_job.status == JobStatus.FAILED:
        return resp.model_copy(update={"processing_status": DocumentProcessingStatus.FAILED})
    return resp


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
