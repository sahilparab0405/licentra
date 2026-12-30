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
from app.modules.agreements import repository
from app.modules.agreements.repository import AgreementRecord
from app.modules.agreements.schemas import (
    AgreementCreateRequest,
    AgreementResponse,
    AgreementStatus,
)
from app.modules.audit import service as audit_service
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import service as catalog_service
from app.modules.identity import service as identity_service
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext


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
