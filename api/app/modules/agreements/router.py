import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import Engine

from app.core.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, MIN_PAGE_LIMIT
from app.modules.agreements import service
from app.modules.agreements.schemas import (
    AgreementCreateRequest,
    AgreementListResponse,
    AgreementResponse,
)
from app.modules.identity.dependencies import (
    get_active_org_context,
    get_engine,
    require_csrf_org_permission,
)
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext

router = APIRouter(prefix="/api/v1/agreements", tags=["agreements"])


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
