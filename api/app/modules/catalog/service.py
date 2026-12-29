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
    BrandRecord,
    CampaignCreatorRecord,
    CampaignRecord,
    CreatorRecord,
)
from app.modules.catalog.schemas import (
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
