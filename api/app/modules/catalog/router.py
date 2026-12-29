import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import Engine

from app.core.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, MIN_PAGE_LIMIT
from app.modules.catalog import service
from app.modules.catalog.schemas import (
    BrandCreateRequest,
    BrandListResponse,
    BrandResponse,
    BrandUpdateRequest,
    CampaignCreateRequest,
    CampaignCreatorResponse,
    CampaignListResponse,
    CampaignResponse,
    CampaignUpdateRequest,
    CreatorCreateRequest,
    CreatorListResponse,
    CreatorResponse,
    CreatorUpdateRequest,
)
from app.modules.identity.dependencies import (
    get_active_org_context,
    get_engine,
    require_csrf_org_permission,
)
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext

brands_router = APIRouter(prefix="/api/v1/brands", tags=["brands"])
creators_router = APIRouter(prefix="/api/v1/creators", tags=["creators"])
campaigns_router = APIRouter(prefix="/api/v1/campaigns", tags=["campaigns"])


# ---------------------------------------------------------------------------
# Brands
# ---------------------------------------------------------------------------


@brands_router.get("", status_code=200, response_model=BrandListResponse)
def list_brands(
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=MIN_PAGE_LIMIT, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> BrandListResponse:
    return service.list_brands(engine, context, cursor=cursor, limit=limit)


@brands_router.post("", status_code=201, response_model=BrandResponse)
def create_brand(
    payload: BrandCreateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> BrandResponse:
    return service.create_brand(engine, context, payload, raw_request_id=x_request_id)


@brands_router.get("/{brand_id}", status_code=200, response_model=BrandResponse)
def get_brand(
    brand_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> BrandResponse:
    return service.get_brand(engine, context, brand_id=brand_id)


@brands_router.patch("/{brand_id}", status_code=200, response_model=BrandResponse)
def update_brand(
    brand_id: uuid.UUID,
    payload: BrandUpdateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> BrandResponse:
    return service.update_brand(
        engine,
        context,
        brand_id=brand_id,
        payload=payload,
        raw_request_id=x_request_id,
    )


# ---------------------------------------------------------------------------
# Creators
# ---------------------------------------------------------------------------


@creators_router.get("", status_code=200, response_model=CreatorListResponse)
def list_creators(
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=MIN_PAGE_LIMIT, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> CreatorListResponse:
    return service.list_creators(engine, context, cursor=cursor, limit=limit)


@creators_router.post("", status_code=201, response_model=CreatorResponse)
def create_creator(
    payload: CreatorCreateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> CreatorResponse:
    return service.create_creator(engine, context, payload, raw_request_id=x_request_id)


@creators_router.get("/{creator_id}", status_code=200, response_model=CreatorResponse)
def get_creator(
    creator_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> CreatorResponse:
    return service.get_creator(engine, context, creator_id=creator_id)


@creators_router.patch("/{creator_id}", status_code=200, response_model=CreatorResponse)
def update_creator(
    creator_id: uuid.UUID,
    payload: CreatorUpdateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> CreatorResponse:
    return service.update_creator(
        engine,
        context,
        creator_id=creator_id,
        payload=payload,
        raw_request_id=x_request_id,
    )


# ---------------------------------------------------------------------------
# Campaigns & campaign-creator links
# ---------------------------------------------------------------------------


@campaigns_router.get("", status_code=200, response_model=CampaignListResponse)
def list_campaigns(
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
    brand_id: uuid.UUID | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=MIN_PAGE_LIMIT, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> CampaignListResponse:
    return service.list_campaigns(
        engine,
        context,
        brand_id=brand_id,
        cursor=cursor,
        limit=limit,
    )


@campaigns_router.post("", status_code=201, response_model=CampaignResponse)
def create_campaign(
    payload: CampaignCreateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> CampaignResponse:
    return service.create_campaign(engine, context, payload, raw_request_id=x_request_id)


@campaigns_router.get("/{campaign_id}", status_code=200, response_model=CampaignResponse)
def get_campaign(
    campaign_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> CampaignResponse:
    return service.get_campaign(engine, context, campaign_id=campaign_id)


@campaigns_router.patch("/{campaign_id}", status_code=200, response_model=CampaignResponse)
def update_campaign(
    campaign_id: uuid.UUID,
    payload: CampaignUpdateRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> CampaignResponse:
    return service.update_campaign(
        engine,
        context,
        campaign_id=campaign_id,
        payload=payload,
        raw_request_id=x_request_id,
    )


@campaigns_router.get(
    "/{campaign_id}/creators",
    status_code=200,
    response_model=list[CreatorResponse],
)
def list_campaign_creators(
    campaign_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> list[CreatorResponse]:
    return service.list_campaign_creators(engine, context, campaign_id=campaign_id)


@campaigns_router.put(
    "/{campaign_id}/creators/{creator_id}",
    status_code=201,
    response_model=CampaignCreatorResponse,
    responses={200: {"model": CampaignCreatorResponse}},
)
def link_creator_to_campaign(
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
    response: Response,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> CampaignCreatorResponse:
    link, created = service.link_creator_to_campaign(
        engine,
        context,
        campaign_id=campaign_id,
        creator_id=creator_id,
        raw_request_id=x_request_id,
    )
    response.status_code = 201 if created else 200
    return link


@campaigns_router.delete("/{campaign_id}/creators/{creator_id}", status_code=204)
def unlink_creator_from_campaign(
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.EDIT_CATALOG_AND_ASSETS)),
    ],
    x_request_id: Annotated[str | None, Header(alias="X-Request-ID")] = None,
) -> Response:
    service.unlink_creator_from_campaign(
        engine,
        context,
        campaign_id=campaign_id,
        creator_id=creator_id,
        raw_request_id=x_request_id,
    )
    return Response(status_code=204)
