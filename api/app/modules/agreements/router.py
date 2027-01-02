import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from sqlalchemy import Engine
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings
from app.core.errors import ProblemError
from app.core.idempotency import (
    IDEMPOTENCY_HEADER_NAME,
    IDEMPOTENCY_REPLAY_HEADER_NAME,
    parse_idempotency_key,
)
from app.core.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, MIN_PAGE_LIMIT
from app.jobs.worker import EmbeddedJobWorker
from app.modules.agreements import service
from app.modules.agreements.pdf_validate import validate_pdf_upload
from app.modules.agreements.schemas import (
    AgreementCreateRequest,
    AgreementListResponse,
    AgreementResponse,
    DocumentExtractResponse,
    DocumentKind,
    DocumentPageListResponse,
    DocumentResponse,
    DocumentUploadResponse,
    TextBlockListResponse,
)
from app.modules.identity.dependencies import (
    get_active_org_context,
    get_engine,
    get_runtime_settings,
    require_csrf_org_permission,
)
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext
from app.storage.base import StorageAdapter

router = APIRouter(prefix="/api/v1/agreements", tags=["agreements"])
documents_router = APIRouter(prefix="/api/v1/documents", tags=["documents"])

_DOWNLOAD_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
    "Content-Disposition": 'attachment; filename="document.pdf"',
    "Content-Security-Policy": "sandbox",
}


def get_storage_adapter(request: Request) -> StorageAdapter:
    adapter: StorageAdapter | None = getattr(request.app.state, "storage_adapter", None)
    if adapter is None:
        raise ProblemError(
            status_code=503,
            code="storage_unavailable",
            title="Document storage is unavailable",
        )
    return adapter


def get_job_worker(request: Request) -> EmbeddedJobWorker | None:
    worker: EmbeddedJobWorker | None = getattr(request.app.state, "job_worker", None)
    return worker


@router.get("", status_code=200, response_model=AgreementListResponse)
def list_agreements(
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=MIN_PAGE_LIMIT, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> AgreementListResponse:
    return service.list_agreements(engine, context, cursor=cursor, limit=limit)


@router.post("", status_code=201, response_model=AgreementResponse)
def create_agreement(
    payload: AgreementCreateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> AgreementResponse:
    return service.create_agreement(engine, context, payload, raw_request_id=x_request_id)


@router.get("/{agreement_id}", status_code=200, response_model=AgreementResponse)
def get_agreement(
    agreement_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> AgreementResponse:
    return service.get_agreement(engine, context, agreement_id=agreement_id)


@router.post(
    "/{agreement_id}/documents",
    status_code=202,
    response_model=DocumentUploadResponse,
)
async def upload_document(
    agreement_id: uuid.UUID,
    response: Response,
    kind: Annotated[DocumentKind, Form()],
    file: Annotated[UploadFile, File()],
    settings: Annotated[Settings, Depends(get_runtime_settings)],
    engine: Annotated[Engine, Depends(get_engine)],
    storage: Annotated[StorageAdapter, Depends(get_storage_adapter)],
    worker: Annotated[EmbeddedJobWorker | None, Depends(get_job_worker)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.UPLOAD_AGREEMENTS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
    idempotency_key: Annotated[str | None, Header(alias=IDEMPOTENCY_HEADER_NAME)] = None,
) -> DocumentUploadResponse:
    if not settings.uploads_enabled:
        raise ProblemError(
            status_code=403,
            code="uploads_disabled",
            title="Document uploads are disabled",
        )
    parsed_idempotency_key = parse_idempotency_key(idempotency_key)
    validated_pdf = await validate_pdf_upload(
        file,
        max_upload_mb=settings.max_upload_mb,
        max_pages=settings.max_pages,
    )
    result = await run_in_threadpool(
        service.upload_document_with_idempotency,
        engine,
        context,
        storage,
        agreement_id=agreement_id,
        kind=kind,
        validated_pdf=validated_pdf,
        uploads_enabled=settings.uploads_enabled,
        job_worker=worker,
        raw_request_id=x_request_id,
        idempotency_key=parsed_idempotency_key,
    )
    if result.replayed:
        response.headers[IDEMPOTENCY_REPLAY_HEADER_NAME] = "true"
    return result.body


@documents_router.get("/{document_id}", status_code=200, response_model=DocumentResponse)
def get_document(
    document_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> DocumentResponse:
    return service.get_document(engine, context, document_id=document_id)


@documents_router.get("/{document_id}/file", status_code=200)
def get_document_file(
    document_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    storage: Annotated[StorageAdapter, Depends(get_storage_adapter)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> Response:
    data = service.get_document_file(engine, context, storage, document_id=document_id)
    return Response(content=data, media_type="application/pdf", headers=_DOWNLOAD_HEADERS)


@documents_router.post(
    "/{document_id}/extract",
    status_code=202,
    response_model=DocumentExtractResponse,
)
def extract_document(
    document_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    worker: Annotated[EmbeddedJobWorker | None, Depends(get_job_worker)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.UPLOAD_AGREEMENTS)),
    ],
) -> DocumentExtractResponse:
    return service.request_document_extraction(
        engine,
        context,
        document_id=document_id,
        job_worker=worker,
    )


@documents_router.get(
    "/{document_id}/pages",
    status_code=200,
    response_model=DocumentPageListResponse,
)
def list_document_pages(
    document_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> DocumentPageListResponse:
    return service.list_document_pages(engine, context, document_id=document_id)


@documents_router.get(
    "/{document_id}/blocks",
    status_code=200,
    response_model=TextBlockListResponse,
)
def list_document_blocks(
    document_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
    page_no: Annotated[int | None, Query(ge=1)] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=MIN_PAGE_LIMIT, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> TextBlockListResponse:
    return service.list_document_blocks(
        engine,
        context,
        document_id=document_id,
        page_no=page_no,
        cursor=cursor,
        limit=limit,
    )
