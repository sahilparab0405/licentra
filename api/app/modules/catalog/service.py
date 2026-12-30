import uuid
from typing import Any

from sqlalchemy import Connection, Engine

from app.core.errors import ProblemError
from app.core.pagination import (
    DEFAULT_PAGE_LIMIT,
    CursorPage,
    build_cursor_page,
    decode_cursor,
    normalize_limit,
)
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.audit import service as audit_service
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import repository
from app.modules.catalog.repository import (
    AssetAgreementRecord,
    AssetRecord,
    BrandRecord,
    CampaignCreatorRecord,
    CampaignRecord,
    CreatorRecord,
)
from app.modules.catalog.schemas import (
    AssetAgreementResponse,
    AssetCreateRequest,
    AssetResponse,
    AssetType,
    AssetUpdateRequest,
    BrandCreateRequest,
    BrandResponse,
    BrandUpdateRequest,
    CampaignCreateRequest,
    CampaignCreatorResponse,
    CampaignResponse,
    CampaignUpdateRequest,
    ContactInfo,
    CreatorCreateRequest,
    CreatorHandle,
    CreatorResponse,
    CreatorUpdateRequest,
)
from app.modules.identity import service as identity_service
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext


def _brand_response(record: BrandRecord) -> BrandResponse:
    return BrandResponse(
        id=record.id,
        org_id=record.org_id,
        name=record.name,
        contact=ContactInfo.model_validate(record.contact),
        notes=record.notes,
        created_at=record.created_at,
        updated_at=record.updated_at,
        created_by=record.created_by,
    )


def _brand_snapshot(record: BrandRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "name": record.name,
        "contact": dict(record.contact),
        "notes": record.notes,
    }


def _creator_response(record: CreatorRecord) -> CreatorResponse:
    return CreatorResponse(
        id=record.id,
        org_id=record.org_id,
        name=record.name,
        handles=[CreatorHandle.model_validate(item) for item in record.handles],
        contact=ContactInfo.model_validate(record.contact),
        notes=record.notes,
        created_at=record.created_at,
        updated_at=record.updated_at,
        created_by=record.created_by,
    )


def _creator_snapshot(record: CreatorRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "name": record.name,
        "handles": [dict(item) for item in record.handles],
        "contact": dict(record.contact),
        "notes": record.notes,
    }


def _campaign_response(record: CampaignRecord) -> CampaignResponse:
    return CampaignResponse(
        id=record.id,
        org_id=record.org_id,
        brand_id=record.brand_id,
        name=record.name,
        start_date=record.start_date,
        end_date=record.end_date,
        created_at=record.created_at,
        updated_at=record.updated_at,
        created_by=record.created_by,
    )


def _campaign_snapshot(record: CampaignRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "brand_id": record.brand_id,
        "name": record.name,
        "start_date": record.start_date,
        "end_date": record.end_date,
    }


def _brand_not_found() -> ProblemError:
    return ProblemError(status_code=404, code="brand_not_found", title="Brand not found")


def _creator_not_found() -> ProblemError:
    return ProblemError(status_code=404, code="creator_not_found", title="Creator not found")


def _campaign_not_found() -> ProblemError:
    return ProblemError(status_code=404, code="campaign_not_found", title="Campaign not found")


def _asset_not_found() -> ProblemError:
    return ProblemError(status_code=404, code="asset_not_found", title="Asset not found")


def _asset_response(record: AssetRecord) -> AssetResponse:
    return AssetResponse(
        id=record.id,
        org_id=record.org_id,
        campaign_id=record.campaign_id,
        creator_id=record.creator_id,
        type=AssetType(record.type),
        title=record.title,
        external_url=record.external_url,
        storage_key=record.storage_key,
        sha256=record.sha256,
        delivered_on=record.delivered_on,
        first_published_on=record.first_published_on,
        created_at=record.created_at,
        updated_at=record.updated_at,
        created_by=record.created_by,
    )


def _asset_snapshot(record: AssetRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "campaign_id": record.campaign_id,
        "creator_id": record.creator_id,
        "type": record.type,
        "title": record.title,
        "external_url": record.external_url,
        "storage_key": record.storage_key,
        "sha256": record.sha256,
        "delivered_on": record.delivered_on,
        "first_published_on": record.first_published_on,
    }


def ensure_brand_exists(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    brand_id: uuid.UUID,
) -> None:
    """Verify ``brand_id`` exists in ``org_id`` on the caller's open connection."""
    if repository.get_brand_by_id(conn, org_id=org_id, brand_id=brand_id) is None:
        raise _brand_not_found()


def ensure_creator_exists(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    creator_id: uuid.UUID,
) -> None:
    """Verify ``creator_id`` exists in ``org_id`` on the caller's open connection."""
    if repository.get_creator_by_id(conn, org_id=org_id, creator_id=creator_id) is None:
        raise _creator_not_found()


def ensure_campaign_exists(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    campaign_id: uuid.UUID,
) -> None:
    """Verify ``campaign_id`` exists in ``org_id`` on the caller's open connection."""
    if repository.get_campaign_by_id(conn, org_id=org_id, campaign_id=campaign_id) is None:
        raise _campaign_not_found()


# ---------------------------------------------------------------------------
# Brands
# ---------------------------------------------------------------------------


def list_brands(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> CursorPage[BrandResponse]:
    resolved_limit = normalize_limit(limit)
    decoded_cursor = decode_cursor(cursor) if cursor is not None else None
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        rows = repository.list_brands(
            conn,
            org_id=context.org.id,
            cursor=decoded_cursor,
            limit=resolved_limit,
        )
    return build_cursor_page(
        rows,
        limit=resolved_limit,
        key_fn=lambda rec: (rec.created_at, rec.id),
        serialize=_brand_response,
    )


def get_brand(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    brand_id: uuid.UUID,
) -> BrandResponse:
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        record = repository.get_brand_by_id(conn, org_id=context.org.id, brand_id=brand_id)
    if record is None:
        raise _brand_not_found()
    return _brand_response(record)


def create_brand(
    engine: Engine,
    context: ActiveOrgContext,
    payload: BrandCreateRequest,
    *,
    raw_request_id: str | None = None,
) -> BrandResponse:
    request_id = audit_service.resolve_request_id(raw_request_id)
    brand_id = uuid.uuid4()
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        created = repository.create_brand(
            conn,
            brand_id=brand_id,
            org_id=org.id,
            name=payload.name,
            contact=payload.contact.to_storage_dict(),
            notes=payload.notes,
            created_by=context.session.user_id,
        )
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.BRAND_CREATED,
            entity_type=AuditEntityType.BRAND,
            entity_id=created.id,
            before=None,
            after=_brand_snapshot(created),
            request_id=request_id,
        )
    return _brand_response(created)


def update_brand(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    brand_id: uuid.UUID,
    payload: BrandUpdateRequest,
    raw_request_id: str | None = None,
) -> BrandResponse:
    request_id = audit_service.resolve_request_id(raw_request_id)
    values: dict[str, Any] = {}
    if "name" in payload.model_fields_set:
        values["name"] = payload.name
    if "contact" in payload.model_fields_set and payload.contact is not None:
        values["contact"] = payload.contact.to_storage_dict()
    if "notes" in payload.model_fields_set:
        values["notes"] = payload.notes

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        existing = repository.get_brand_for_update(conn, org_id=org.id, brand_id=brand_id)
        if existing is None:
            raise _brand_not_found()
        updated = repository.update_brand(
            conn,
            org_id=org.id,
            brand_id=brand_id,
            values=values,
        )
        if updated is None:
            raise _brand_not_found()
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.BRAND_UPDATED,
            entity_type=AuditEntityType.BRAND,
            entity_id=updated.id,
            before=_brand_snapshot(existing),
            after=_brand_snapshot(updated),
            request_id=request_id,
        )
    return _brand_response(updated)


# ---------------------------------------------------------------------------
# Creators
# ---------------------------------------------------------------------------


def list_creators(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> CursorPage[CreatorResponse]:
    resolved_limit = normalize_limit(limit)
    decoded_cursor = decode_cursor(cursor) if cursor is not None else None
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        rows = repository.list_creators(
            conn,
            org_id=context.org.id,
            cursor=decoded_cursor,
            limit=resolved_limit,
        )
    return build_cursor_page(
        rows,
        limit=resolved_limit,
        key_fn=lambda rec: (rec.created_at, rec.id),
        serialize=_creator_response,
    )


def get_creator(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    creator_id: uuid.UUID,
) -> CreatorResponse:
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        record = repository.get_creator_by_id(conn, org_id=context.org.id, creator_id=creator_id)
    if record is None:
        raise _creator_not_found()
    return _creator_response(record)


def create_creator(
    engine: Engine,
    context: ActiveOrgContext,
    payload: CreatorCreateRequest,
    *,
    raw_request_id: str | None = None,
) -> CreatorResponse:
    request_id = audit_service.resolve_request_id(raw_request_id)
    creator_id = uuid.uuid4()
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        created = repository.create_creator(
            conn,
            creator_id=creator_id,
            org_id=org.id,
            name=payload.name,
            handles=[h.to_storage_dict() for h in payload.handles],
            contact=payload.contact.to_storage_dict(),
            notes=payload.notes,
            created_by=context.session.user_id,
        )
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.CREATOR_CREATED,
            entity_type=AuditEntityType.CREATOR,
            entity_id=created.id,
            before=None,
            after=_creator_snapshot(created),
            request_id=request_id,
        )
    return _creator_response(created)


def update_creator(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    creator_id: uuid.UUID,
    payload: CreatorUpdateRequest,
    raw_request_id: str | None = None,
) -> CreatorResponse:
    request_id = audit_service.resolve_request_id(raw_request_id)
    values: dict[str, Any] = {}
    if "name" in payload.model_fields_set:
        values["name"] = payload.name
    if "handles" in payload.model_fields_set and payload.handles is not None:
        values["handles"] = [h.to_storage_dict() for h in payload.handles]
    if "contact" in payload.model_fields_set and payload.contact is not None:
        values["contact"] = payload.contact.to_storage_dict()
    if "notes" in payload.model_fields_set:
        values["notes"] = payload.notes

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        existing = repository.get_creator_for_update(conn, org_id=org.id, creator_id=creator_id)
        if existing is None:
            raise _creator_not_found()
        updated = repository.update_creator(
            conn,
            org_id=org.id,
            creator_id=creator_id,
            values=values,
        )
        if updated is None:
            raise _creator_not_found()
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.CREATOR_UPDATED,
            entity_type=AuditEntityType.CREATOR,
            entity_id=updated.id,
            before=_creator_snapshot(existing),
            after=_creator_snapshot(updated),
            request_id=request_id,
        )
    return _creator_response(updated)


# ---------------------------------------------------------------------------
# Campaigns
# ---------------------------------------------------------------------------


def list_campaigns(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    brand_id: uuid.UUID | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> CursorPage[CampaignResponse]:
    resolved_limit = normalize_limit(limit)
    decoded_cursor = decode_cursor(cursor) if cursor is not None else None
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        rows = repository.list_campaigns(
            conn,
            org_id=context.org.id,
            brand_id=brand_id,
            cursor=decoded_cursor,
            limit=resolved_limit,
        )
    return build_cursor_page(
        rows,
        limit=resolved_limit,
        key_fn=lambda rec: (rec.created_at, rec.id),
        serialize=_campaign_response,
    )


def get_campaign(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    campaign_id: uuid.UUID,
) -> CampaignResponse:
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        record = repository.get_campaign_by_id(conn, org_id=context.org.id, campaign_id=campaign_id)
    if record is None:
        raise _campaign_not_found()
    return _campaign_response(record)


def create_campaign(
    engine: Engine,
    context: ActiveOrgContext,
    payload: CampaignCreateRequest,
    *,
    raw_request_id: str | None = None,
) -> CampaignResponse:
    request_id = audit_service.resolve_request_id(raw_request_id)
    campaign_id = uuid.uuid4()
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        brand = repository.get_brand_by_id(conn, org_id=org.id, brand_id=payload.brand_id)
        if brand is None:
            raise _brand_not_found()
        created = repository.create_campaign(
            conn,
            campaign_id=campaign_id,
            org_id=org.id,
            brand_id=payload.brand_id,
            name=payload.name,
            start_date=payload.start_date,
            end_date=payload.end_date,
            created_by=context.session.user_id,
        )
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.CAMPAIGN_CREATED,
            entity_type=AuditEntityType.CAMPAIGN,
            entity_id=created.id,
            before=None,
            after=_campaign_snapshot(created),
            request_id=request_id,
        )
    return _campaign_response(created)


def update_campaign(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    campaign_id: uuid.UUID,
    payload: CampaignUpdateRequest,
    raw_request_id: str | None = None,
) -> CampaignResponse:
    request_id = audit_service.resolve_request_id(raw_request_id)
    fields = payload.model_fields_set

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        existing = repository.get_campaign_for_update(conn, org_id=org.id, campaign_id=campaign_id)
        if existing is None:
            raise _campaign_not_found()

        if "brand_id" in fields and payload.brand_id is not None:
            brand = repository.get_brand_by_id(conn, org_id=org.id, brand_id=payload.brand_id)
            if brand is None:
                raise _brand_not_found()

        effective_start = payload.start_date if "start_date" in fields else existing.start_date
        effective_end = payload.end_date if "end_date" in fields else existing.end_date
        if (
            effective_start is not None
            and effective_end is not None
            and effective_end < effective_start
        ):
            raise ProblemError(
                status_code=422,
                code="invalid_date_range",
                title="Invalid campaign date range",
                detail="end_date must be on or after start_date.",
            )

        values: dict[str, Any] = {}
        if "brand_id" in fields and payload.brand_id is not None:
            values["brand_id"] = payload.brand_id
        if "name" in fields:
            values["name"] = payload.name
        if "start_date" in fields:
            values["start_date"] = payload.start_date
        if "end_date" in fields:
            values["end_date"] = payload.end_date

        updated = repository.update_campaign(
            conn,
            org_id=org.id,
            campaign_id=campaign_id,
            values=values,
        )
        if updated is None:
            raise _campaign_not_found()
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.CAMPAIGN_UPDATED,
            entity_type=AuditEntityType.CAMPAIGN,
            entity_id=updated.id,
            before=_campaign_snapshot(existing),
            after=_campaign_snapshot(updated),
            request_id=request_id,
        )
    return _campaign_response(updated)


# ---------------------------------------------------------------------------
# Campaign-creator links
# ---------------------------------------------------------------------------


def _campaign_creator_response(record: CampaignCreatorRecord) -> CampaignCreatorResponse:
    return CampaignCreatorResponse(
        id=record.id,
        org_id=record.org_id,
        campaign_id=record.campaign_id,
        creator_id=record.creator_id,
        created_at=record.created_at,
        created_by=record.created_by,
    )


def _campaign_creator_snapshot(record: CampaignCreatorRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "campaign_id": record.campaign_id,
        "creator_id": record.creator_id,
    }


def list_campaign_creators(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    campaign_id: uuid.UUID,
) -> list[CreatorResponse]:
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        campaign = repository.get_campaign_by_id(
            conn, org_id=context.org.id, campaign_id=campaign_id
        )
        if campaign is None:
            raise _campaign_not_found()
        rows = repository.list_creators_for_campaign(
            conn, org_id=context.org.id, campaign_id=campaign_id
        )
    return [_creator_response(row) for row in rows]


def link_creator_to_campaign(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
    raw_request_id: str | None = None,
) -> tuple[CampaignCreatorResponse, bool]:
    """Idempotently link a creator to a campaign; returns ``(link, created)``."""
    request_id = audit_service.resolve_request_id(raw_request_id)
    link_id = uuid.uuid4()
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        campaign = repository.get_campaign_by_id(conn, org_id=org.id, campaign_id=campaign_id)
        if campaign is None:
            raise _campaign_not_found()
        creator = repository.get_creator_by_id(conn, org_id=org.id, creator_id=creator_id)
        if creator is None:
            raise _creator_not_found()

        inserted = repository.insert_campaign_creator_if_absent(
            conn,
            link_id=link_id,
            org_id=org.id,
            campaign_id=campaign_id,
            creator_id=creator_id,
            created_by=context.session.user_id,
        )
        if inserted is not None:
            audit_service.record_event(
                conn,
                org_id=org.id,
                actor_id=context.session.user_id,
                action=AuditAction.CAMPAIGN_CREATOR_LINKED,
                entity_type=AuditEntityType.CAMPAIGN_CREATOR,
                entity_id=inserted.id,
                before=None,
                after=_campaign_creator_snapshot(inserted),
                request_id=request_id,
            )
            return _campaign_creator_response(inserted), True

        existing = repository.get_campaign_creator_link(
            conn,
            org_id=org.id,
            campaign_id=campaign_id,
            creator_id=creator_id,
        )
        if existing is None:
            raise ProblemError(
                status_code=409,
                code="link_conflict",
                title="Campaign-creator link changed concurrently",
                detail="Please retry the request.",
            )
        return _campaign_creator_response(existing), False


def unlink_creator_from_campaign(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    campaign_id: uuid.UUID,
    creator_id: uuid.UUID,
    raw_request_id: str | None = None,
) -> None:
    request_id = audit_service.resolve_request_id(raw_request_id)
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        campaign = repository.get_campaign_by_id(conn, org_id=org.id, campaign_id=campaign_id)
        if campaign is None:
            raise _campaign_not_found()
        creator = repository.get_creator_by_id(conn, org_id=org.id, creator_id=creator_id)
        if creator is None:
            raise _creator_not_found()

        deleted = repository.delete_campaign_creator_link(
            conn,
            org_id=org.id,
            campaign_id=campaign_id,
            creator_id=creator_id,
        )
        if deleted is None:
            raise ProblemError(
                status_code=404,
                code="campaign_creator_not_found",
                title="Creator is not linked to this campaign",
            )
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.CAMPAIGN_CREATOR_UNLINKED,
            entity_type=AuditEntityType.CAMPAIGN_CREATOR,
            entity_id=deleted.id,
            before=_campaign_creator_snapshot(deleted),
            after=None,
            request_id=request_id,
        )


# ---------------------------------------------------------------------------
# Assets
# ---------------------------------------------------------------------------


def list_assets(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    campaign_id: uuid.UUID | None = None,
    creator_id: uuid.UUID | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> CursorPage[AssetResponse]:
    resolved_limit = normalize_limit(limit)
    decoded_cursor = decode_cursor(cursor) if cursor is not None else None
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        rows = repository.list_assets(
            conn,
            org_id=context.org.id,
            campaign_id=campaign_id,
            creator_id=creator_id,
            cursor=decoded_cursor,
            limit=resolved_limit,
        )
    return build_cursor_page(
        rows,
        limit=resolved_limit,
        key_fn=lambda rec: (rec.created_at, rec.id),
        serialize=_asset_response,
    )


def get_asset(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    asset_id: uuid.UUID,
) -> AssetResponse:
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        record = repository.get_asset_by_id(conn, org_id=context.org.id, asset_id=asset_id)
    if record is None:
        raise _asset_not_found()
    return _asset_response(record)


def create_asset(
    engine: Engine,
    context: ActiveOrgContext,
    payload: AssetCreateRequest,
    *,
    raw_request_id: str | None = None,
) -> AssetResponse:
    request_id = audit_service.resolve_request_id(raw_request_id)
    asset_id = uuid.uuid4()
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        ensure_campaign_exists(conn, org_id=org.id, campaign_id=payload.campaign_id)
        ensure_creator_exists(conn, org_id=org.id, creator_id=payload.creator_id)
        created = repository.create_asset(
            conn,
            asset_id=asset_id,
            org_id=org.id,
            campaign_id=payload.campaign_id,
            creator_id=payload.creator_id,
            asset_type=payload.type.value,
            title=payload.title,
            external_url=payload.external_url,
            storage_key=payload.storage_key,
            sha256=payload.sha256,
            delivered_on=payload.delivered_on,
            first_published_on=payload.first_published_on,
            created_by=context.session.user_id,
        )
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.ASSET_CREATED,
            entity_type=AuditEntityType.ASSET,
            entity_id=created.id,
            before=None,
            after=_asset_snapshot(created),
            request_id=request_id,
        )
    return _asset_response(created)


def update_asset(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    asset_id: uuid.UUID,
    payload: AssetUpdateRequest,
    raw_request_id: str | None = None,
) -> AssetResponse:
    request_id = audit_service.resolve_request_id(raw_request_id)
    fields = payload.model_fields_set

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        existing = repository.get_asset_for_update(conn, org_id=org.id, asset_id=asset_id)
        if existing is None:
            raise _asset_not_found()

        if "campaign_id" in fields and payload.campaign_id is not None:
            ensure_campaign_exists(conn, org_id=org.id, campaign_id=payload.campaign_id)
        if "creator_id" in fields and payload.creator_id is not None:
            ensure_creator_exists(conn, org_id=org.id, creator_id=payload.creator_id)

        effective_external_url = (
            payload.external_url if "external_url" in fields else existing.external_url
        )
        effective_storage_key = (
            payload.storage_key if "storage_key" in fields else existing.storage_key
        )
        if effective_external_url is not None and effective_storage_key is not None:
            raise ProblemError(
                status_code=422,
                code="invalid_asset_location",
                title="Invalid asset location",
                detail="external_url and storage_key are mutually exclusive.",
            )

        values: dict[str, Any] = {}
        if "campaign_id" in fields and payload.campaign_id is not None:
            values["campaign_id"] = payload.campaign_id
        if "creator_id" in fields and payload.creator_id is not None:
            values["creator_id"] = payload.creator_id
        if "type" in fields and payload.type is not None:
            values["type"] = payload.type.value
        if "title" in fields:
            values["title"] = payload.title
        if "external_url" in fields:
            values["external_url"] = payload.external_url
        if "storage_key" in fields:
            values["storage_key"] = payload.storage_key
        if "sha256" in fields:
            values["sha256"] = payload.sha256
        if "delivered_on" in fields:
            values["delivered_on"] = payload.delivered_on
        if "first_published_on" in fields:
            values["first_published_on"] = payload.first_published_on

        updated = repository.update_asset(
            conn,
            org_id=org.id,
            asset_id=asset_id,
            values=values,
        )
        if updated is None:
            raise _asset_not_found()
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.ASSET_UPDATED,
            entity_type=AuditEntityType.ASSET,
            entity_id=updated.id,
            before=_asset_snapshot(existing),
            after=_asset_snapshot(updated),
            request_id=request_id,
        )
    return _asset_response(updated)


# ---------------------------------------------------------------------------
# Asset-agreement links
# ---------------------------------------------------------------------------


def _asset_agreement_response(record: AssetAgreementRecord) -> AssetAgreementResponse:
    return AssetAgreementResponse(
        id=record.id,
        org_id=record.org_id,
        asset_id=record.asset_id,
        agreement_id=record.agreement_id,
        created_at=record.created_at,
        created_by=record.created_by,
    )


def _asset_agreement_snapshot(record: AssetAgreementRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "asset_id": record.asset_id,
        "agreement_id": record.agreement_id,
    }


def link_agreement_to_asset(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    asset_id: uuid.UUID,
    agreement_id: uuid.UUID,
    raw_request_id: str | None = None,
) -> tuple[AssetAgreementResponse, bool]:
    """Idempotently link an agreement to an asset; returns ``(link, created)``."""
    from app.modules.agreements import service as agreements_service

    request_id = audit_service.resolve_request_id(raw_request_id)
    link_id = uuid.uuid4()
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        asset = repository.get_asset_by_id(conn, org_id=org.id, asset_id=asset_id)
        if asset is None:
            raise _asset_not_found()
        agreements_service.ensure_agreement_exists(conn, org_id=org.id, agreement_id=agreement_id)

        inserted = repository.insert_asset_agreement_if_absent(
            conn,
            link_id=link_id,
            org_id=org.id,
            asset_id=asset_id,
            agreement_id=agreement_id,
            created_by=context.session.user_id,
        )
        if inserted is not None:
            audit_service.record_event(
                conn,
                org_id=org.id,
                actor_id=context.session.user_id,
                action=AuditAction.ASSET_AGREEMENT_LINKED,
                entity_type=AuditEntityType.ASSET_AGREEMENT,
                entity_id=inserted.id,
                before=None,
                after=_asset_agreement_snapshot(inserted),
                request_id=request_id,
            )
            return _asset_agreement_response(inserted), True

        existing = repository.get_asset_agreement_link(
            conn,
            org_id=org.id,
            asset_id=asset_id,
            agreement_id=agreement_id,
        )
        if existing is None:
            raise ProblemError(
                status_code=409,
                code="link_conflict",
                title="Asset-agreement link changed concurrently",
                detail="Please retry the request.",
            )
        return _asset_agreement_response(existing), False


def unlink_agreement_from_asset(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    asset_id: uuid.UUID,
    agreement_id: uuid.UUID,
    raw_request_id: str | None = None,
) -> None:
    from app.modules.agreements import service as agreements_service

    request_id = audit_service.resolve_request_id(raw_request_id)
    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = identity_service.lock_org_and_authorize(
            conn,
            context,
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        asset = repository.get_asset_by_id(conn, org_id=org.id, asset_id=asset_id)
        if asset is None:
            raise _asset_not_found()
        agreements_service.ensure_agreement_exists(conn, org_id=org.id, agreement_id=agreement_id)

        deleted = repository.delete_asset_agreement_link(
            conn,
            org_id=org.id,
            asset_id=asset_id,
            agreement_id=agreement_id,
        )
        if deleted is None:
            raise ProblemError(
                status_code=404,
                code="asset_agreement_not_found",
                title="Agreement is not linked to this asset",
            )
        audit_service.record_event(
            conn,
            org_id=org.id,
            actor_id=context.session.user_id,
            action=AuditAction.ASSET_AGREEMENT_UNLINKED,
            entity_type=AuditEntityType.ASSET_AGREEMENT,
            entity_id=deleted.id,
            before=_asset_agreement_snapshot(deleted),
            after=None,
            request_id=request_id,
        )
