import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, insert, select

from app.core.pagination import DEFAULT_PAGE_LIMIT, Cursor, keyset_desc_filter
from app.modules.audit.models import AuditEvent


@dataclass(frozen=True, slots=True)
class AuditEventRecord:
    id: uuid.UUID
    org_id: uuid.UUID
    actor_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: uuid.UUID
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    request_id: str | None
    created_at: datetime


def insert_audit_event(
    conn: Connection,
    *,
    event_id: uuid.UUID,
    org_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    request_id: str | None,
) -> None:
    """Insert one append-only audit row using the caller's open transaction connection."""
    conn.execute(
        insert(AuditEvent).values(
            id=event_id,
            org_id=org_id,
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            before=before,
            after=after,
            request_id=request_id,
            created_by=actor_id,
        )
    )


def list_audit_events(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
    action: str | None = None,
    cursor: Cursor | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> list[AuditEventRecord]:
    """List up to ``limit + 1`` audit events strictly scoped to ``org_id``."""
    stmt = select(
        AuditEvent.id,
        AuditEvent.org_id,
        AuditEvent.actor_id,
        AuditEvent.action,
        AuditEvent.entity_type,
        AuditEvent.entity_id,
        AuditEvent.before,
        AuditEvent.after,
        AuditEvent.request_id,
        AuditEvent.created_at,
    ).where(AuditEvent.org_id == org_id)

    if entity_type is not None:
        stmt = stmt.where(AuditEvent.entity_type == entity_type)
    if entity_id is not None:
        stmt = stmt.where(AuditEvent.entity_id == entity_id)
    if action is not None:
        stmt = stmt.where(AuditEvent.action == action)
    if cursor is not None:
        stmt = stmt.where(keyset_desc_filter(AuditEvent.created_at, AuditEvent.id, cursor))

    stmt = stmt.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit + 1)

    return [
        AuditEventRecord(
            id=row[0],
            org_id=row[1],
            actor_id=row[2],
            action=str(row[3]),
            entity_type=str(row[4]),
            entity_id=row[5],
            before=row[6],
            after=row[7],
            request_id=str(row[8]) if row[8] is not None else None,
            created_at=row[9],
        )
        for row in conn.execute(stmt).all()
    ]
