"""FastAPI routers for T16 draft terms, relations, and category review checklists."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import Engine

from app.core.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, MIN_PAGE_LIMIT
from app.modules.identity.dependencies import (
    get_active_org_context,
    get_engine,
    require_csrf_org_permission,
)
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext
from app.modules.rights import service
from app.modules.rights.schemas import (
    CategoryReviewListResponse,
    CategoryReviewResponse,
    CategoryReviewUpsertRequest,
    DraftRelationCreateRequest,
    DraftRelationListResponse,
    DraftRelationResponse,
    DraftTermCreateRequest,
    DraftTermListResponse,
    DraftTermResponse,
    DraftTermUpdateRequest,
    PublishedRightsListResponse,
    PublishRightsRequest,
    RightsVersionListResponse,
    RightsVersionResponse,
    TermCategory,
)

router = APIRouter(prefix="/api/v1/agreements", tags=["rights"])
draft_terms_router = APIRouter(prefix="/api/v1/draft-terms", tags=["rights"])
relations_router = APIRouter(prefix="/api/v1/relations", tags=["rights"])
inventory_router = APIRouter(prefix="/api/v1/rights", tags=["rights"])


@router.get("/{agreement_id}/draft-terms", status_code=200, response_model=DraftTermListResponse)
def list_draft_terms(
    agreement_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> DraftTermListResponse:
    return service.list_draft_terms(engine, context, agreement_id=agreement_id)


@router.post("/{agreement_id}/draft-terms", status_code=201, response_model=DraftTermResponse)
def create_draft_term(
    agreement_id: uuid.UUID,
    payload: DraftTermCreateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.CONFIRM_AND_PUBLISH_RIGHTS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> DraftTermResponse:
    return service.create_draft_term(
        engine,
        context,
        agreement_id=agreement_id,
        body=payload,
        raw_request_id=x_request_id,
    )


@draft_terms_router.patch("/{draft_term_id}", status_code=200, response_model=DraftTermResponse)
def update_draft_term(
    draft_term_id: uuid.UUID,
    payload: DraftTermUpdateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.CONFIRM_AND_PUBLISH_RIGHTS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> DraftTermResponse:
    return service.update_draft_term(
        engine,
        context,
        draft_term_id=draft_term_id,
        body=payload,
        raw_request_id=x_request_id,
    )


@router.get("/{agreement_id}/relations", status_code=200, response_model=DraftRelationListResponse)
def list_draft_relations(
    agreement_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> DraftRelationListResponse:
    return service.list_draft_relations(engine, context, agreement_id=agreement_id)


@router.post("/{agreement_id}/relations", status_code=201, response_model=DraftRelationResponse)
def create_draft_relation(
    agreement_id: uuid.UUID,
    payload: DraftRelationCreateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.CONFIRM_AND_PUBLISH_RIGHTS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> DraftRelationResponse:
    return service.create_draft_relation(
        engine,
        context,
        agreement_id=agreement_id,
        body=payload,
        raw_request_id=x_request_id,
    )


@relations_router.delete("/{relation_id}", status_code=204)
def delete_draft_relation(
    relation_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.CONFIRM_AND_PUBLISH_RIGHTS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> None:
    service.delete_draft_relation(
        engine,
        context,
        relation_id=relation_id,
        raw_request_id=x_request_id,
    )


@router.get(
    "/{agreement_id}/categories",
    status_code=200,
    response_model=CategoryReviewListResponse,
)
def list_category_reviews(
    agreement_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> CategoryReviewListResponse:
    return service.list_category_reviews(engine, context, agreement_id=agreement_id)


@router.put(
    "/{agreement_id}/categories/{category}",
    status_code=200,
    response_model=CategoryReviewResponse,
)
def upsert_category_review(
    agreement_id: uuid.UUID,
    category: TermCategory,
    payload: CategoryReviewUpsertRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.CONFIRM_AND_PUBLISH_RIGHTS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> CategoryReviewResponse:
    return service.upsert_category_review(
        engine,
        context,
        agreement_id=agreement_id,
        category=category,
        body=payload,
        raw_request_id=x_request_id,
    )


@router.post(
    "/{agreement_id}/publish",
    status_code=201,
    response_model=RightsVersionResponse,
)
def publish_rights_version(
    agreement_id: uuid.UUID,
    payload: PublishRightsRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.CONFIRM_AND_PUBLISH_RIGHTS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> RightsVersionResponse:
    return service.publish_rights_version(
        engine,
        context,
        agreement_id=agreement_id,
        body=payload,
        raw_request_id=x_request_id,
    )


@router.get(
    "/{agreement_id}/versions",
    status_code=200,
    response_model=RightsVersionListResponse,
)
def list_rights_versions(
    agreement_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> RightsVersionListResponse:
    return service.list_rights_versions(engine, context, agreement_id=agreement_id)


@inventory_router.get("", status_code=200, response_model=PublishedRightsListResponse)
def list_published_rights(
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
    agreement_id: uuid.UUID | None = None,
    category: TermCategory | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=MIN_PAGE_LIMIT, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> PublishedRightsListResponse:
    return service.list_published_rights(
        engine,
        context,
        agreement_id=agreement_id,
        category=category,
        cursor=cursor,
        limit=limit,
    )
