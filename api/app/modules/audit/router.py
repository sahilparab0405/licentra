import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Engine

from app.core.pagination import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT, MIN_PAGE_LIMIT
from app.modules.audit import service
from app.modules.audit.schemas import AuditAction, AuditEntityType, AuditEventListResponse
from app.modules.identity.dependencies import get_engine, require_org_permission
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


@router.get("", status_code=200, response_model=AuditEventListResponse)
def list_audit_events(
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_org_permission(Action.VIEW_AUDIT_LOG)),
    ],
    entity_type: AuditEntityType | None = None,
    entity_id: uuid.UUID | None = None,
    action: AuditAction | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=MIN_PAGE_LIMIT, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
) -> AuditEventListResponse:
    return service.list_events(
        engine,
        context,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        cursor=cursor,
        limit=limit,
    )
