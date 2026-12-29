import re
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from enum import Enum
from typing import Any

from sqlalchemy import Connection, Engine

from app.core.pagination import (
    DEFAULT_PAGE_LIMIT,
    CursorPage,
    build_cursor_page,
    decode_cursor,
    normalize_limit,
)
from app.core.tenancy import tenant_connect
from app.modules.audit import repository
from app.modules.audit.repository import AuditEventRecord
from app.modules.audit.schemas import AuditAction, AuditEntityType, AuditEventResponse
from app.modules.identity.service import ActiveOrgContext

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def resolve_request_id(raw: str | None) -> str:
    """Return ``raw`` if it matches the safe ASCII request-ID pattern, else a new UUIDv4."""
    if isinstance(raw, str) and _REQUEST_ID_PATTERN.fullmatch(raw) is not None:
        return raw
    return str(uuid.uuid4())


def to_json_safe(value: Any) -> Any:
    """Convert known safe Python types into JSON-serializable values; reject arbitrary objects."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Audit snapshot datetimes must be timezone-aware.")
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return to_json_safe(value.value)
    if isinstance(value, Mapping):
        return {str(k): to_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_safe(item) for item in value]
    raise TypeError(f"Unsupported audit snapshot value type: {type(value).__name__}")


def _sanitize_snapshot(snapshot: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    if not isinstance(snapshot, Mapping):
        raise TypeError("Audit snapshots must be mappings or None.")
    return {str(k): to_json_safe(v) for k, v in snapshot.items()}


def record_event(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    action: AuditAction | str,
    entity_type: AuditEntityType | str,
    entity_id: uuid.UUID,
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    request_id: str | None = None,
) -> uuid.UUID:
    """Append an audit event inside the caller's active transaction connection.

    Never opens, commits, rolls back, or closes a transaction or connection.
    """
    action_value = action.value if isinstance(action, AuditAction) else action
    entity_type_value = (
        entity_type.value if isinstance(entity_type, AuditEntityType) else entity_type
    )
    if not isinstance(action_value, str) or not action_value.strip():
        raise ValueError("Audit action must be a non-blank string.")
    if not isinstance(entity_type_value, str) or not entity_type_value.strip():
        raise ValueError("Audit entity_type must be a non-blank string.")

    event_id = uuid.uuid4()
    safe_request_id = None if request_id is None else resolve_request_id(request_id)
    repository.insert_audit_event(
        conn,
        event_id=event_id,
        org_id=org_id,
        actor_id=actor_id,
        action=action_value.strip(),
        entity_type=entity_type_value.strip(),
        entity_id=entity_id,
        before=_sanitize_snapshot(before),
        after=_sanitize_snapshot(after),
        request_id=safe_request_id,
    )
    return event_id


def _to_response(record: AuditEventRecord) -> AuditEventResponse:
    return AuditEventResponse(
        id=record.id,
        org_id=record.org_id,
        actor_id=record.actor_id,
        action=record.action,
        entity_type=record.entity_type,
        entity_id=record.entity_id,
        before=record.before,
        after=record.after,
        request_id=record.request_id,
        created_at=record.created_at,
    )


def list_events(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    entity_type: AuditEntityType | None = None,
    entity_id: uuid.UUID | None = None,
    action: AuditAction | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> CursorPage[AuditEventResponse]:
    """List paginated audit events for the caller's active organization."""
    resolved_limit = normalize_limit(limit)
    decoded_cursor = decode_cursor(cursor) if cursor is not None else None

    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        rows = repository.list_audit_events(
            conn,
            org_id=context.org.id,
            entity_type=entity_type.value if entity_type is not None else None,
            entity_id=entity_id,
            action=action.value if action is not None else None,
            cursor=decoded_cursor,
            limit=resolved_limit,
        )

    return build_cursor_page(
        rows,
        limit=resolved_limit,
        key_fn=lambda rec: (rec.created_at, rec.id),
        serialize=_to_response,
    )
