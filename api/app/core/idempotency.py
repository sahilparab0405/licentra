"""Reusable tenant-scoped HTTP idempotency storage and validation helpers.

Runtime role ``licentra_app`` receives ``SELECT`` and ``INSERT`` only (no runtime
``UPDATE`` or ``DELETE``). Stored rows remain reserved until scheduled maintenance
purges expired entries.
"""

import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Connection,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.errors import ProblemError

IDEMPOTENCY_HEADER_NAME = "Idempotency-Key"
IDEMPOTENCY_REPLAY_HEADER_NAME = "Idempotent-Replay"
DEFAULT_IDEMPOTENCY_TTL_SECONDS = 24 * 3600
MAX_IDEMPOTENCY_KEY_LENGTH = 128
IDEMPOTENCY_UNIQUE_CONSTRAINT = "uq_idempotency_keys_org_key_route"

_KEY_FORMAT_CHECK_SQL = "btrim(key) <> '' AND char_length(key) <= 128"
_ROUTE_NON_BLANK_CHECK_SQL = "btrim(route) <> ''"
_BODY_HASH_HEX_CHECK_SQL = "body_hash ~ '^[0-9a-f]{64}$'"
_RESPONSE_STATUS_RANGE_CHECK_SQL = "response_status >= 200 AND response_status < 300"
_RESPONSE_BODY_OBJECT_CHECK_SQL = "jsonb_typeof(response_body) = 'object'"
_EXPIRES_AFTER_CREATED_CHECK_SQL = "expires_at > created_at"


class IdempotencyKey(Base):
    """Tenant-scoped append-only HTTP idempotency record with forced RLS."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_idempotency_keys_org_id"),
        UniqueConstraint("org_id", "key", "route", name=IDEMPOTENCY_UNIQUE_CONSTRAINT),
        CheckConstraint(_KEY_FORMAT_CHECK_SQL, name="ck_idempotency_keys_key_format"),
        CheckConstraint(_ROUTE_NON_BLANK_CHECK_SQL, name="ck_idempotency_keys_route_non_blank"),
        CheckConstraint(_BODY_HASH_HEX_CHECK_SQL, name="ck_idempotency_keys_body_hash_hex"),
        CheckConstraint(
            _RESPONSE_STATUS_RANGE_CHECK_SQL,
            name="ck_idempotency_keys_response_status_range",
        ),
        CheckConstraint(
            _RESPONSE_BODY_OBJECT_CHECK_SQL,
            name="ck_idempotency_keys_response_body_object",
        ),
        CheckConstraint(
            _EXPIRES_AFTER_CREATED_CHECK_SQL,
            name="ck_idempotency_keys_expires_after_created",
        ),
        Index("ix_idempotency_keys_org_expires_at", "org_id", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_idempotency_keys_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    key: Mapped[str] = mapped_column(Text, nullable=False)
    route: Mapped[str] = mapped_column(Text, nullable=False)
    body_hash: Mapped[str] = mapped_column(Text, nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB(astext_type=Text()), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_idempotency_keys_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


@dataclass(frozen=True, slots=True)
class IdempotencyRecord:
    """Explicit scalar projection of one stored ``idempotency_keys`` row."""

    id: uuid.UUID
    org_id: uuid.UUID
    key: str
    route: str
    body_hash: str
    response_status: int
    response_body: dict[str, Any]
    expires_at: datetime
    created_at: datetime
    created_by: uuid.UUID | None


def invalid_idempotency_key() -> ProblemError:
    """Return the canonical 400 error for a malformed ``Idempotency-Key`` header."""
    return ProblemError(
        status_code=400,
        code="invalid_idempotency_key",
        title="Invalid Idempotency-Key header",
    )


def idempotency_key_conflict() -> ProblemError:
    """Return the canonical 409 error when a key is reused with a different request."""
    return ProblemError(
        status_code=409,
        code="idempotency_key_conflict",
        title="Idempotency-Key was already used with a different request",
    )


def parse_idempotency_key(raw: str | None) -> str | None:
    """Validate an optional ``Idempotency-Key`` header value strictly."""
    if raw is None:
        return None
    if not raw or raw != raw.strip() or len(raw) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise invalid_idempotency_key()
    if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in raw):
        raise invalid_idempotency_key()
    return raw


def compute_request_body_hash(payload: Mapping[str, Any]) -> str:
    """Return the deterministic lowercase SHA-256 hex digest of a canonical JSON object."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_replay_hash(record: IdempotencyRecord, *, body_hash: str) -> None:
    """Raise 409 ``idempotency_key_conflict`` when a stored record's digest differs."""
    if record.body_hash != body_hash:
        raise idempotency_key_conflict()


def _require_utc(now: datetime | None) -> datetime:
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None:
        raise ValueError("Idempotency timestamps must be timezone-aware.")
    return current.astimezone(UTC)


def _row_to_record(row: Any) -> IdempotencyRecord:
    return IdempotencyRecord(
        id=row.id,
        org_id=row.org_id,
        key=row.key,
        route=row.route,
        body_hash=row.body_hash,
        response_status=int(row.response_status),
        response_body=dict(row.response_body),
        expires_at=row.expires_at,
        created_at=row.created_at,
        created_by=row.created_by,
    )


_RECORD_COLUMNS = (
    IdempotencyKey.id,
    IdempotencyKey.org_id,
    IdempotencyKey.key,
    IdempotencyKey.route,
    IdempotencyKey.body_hash,
    IdempotencyKey.response_status,
    IdempotencyKey.response_body,
    IdempotencyKey.expires_at,
    IdempotencyKey.created_at,
    IdempotencyKey.created_by,
)


def get_idempotency_record(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    key: str,
    route: str,
) -> IdempotencyRecord | None:
    """Fetch a stored idempotency record for ``(org_id, key, route)`` if present."""
    stmt = select(*_RECORD_COLUMNS).where(
        IdempotencyKey.org_id == org_id,
        IdempotencyKey.key == key,
        IdempotencyKey.route == route,
    )
    row = conn.execute(stmt).one_or_none()
    if row is None:
        return None
    return _row_to_record(row)


def insert_idempotency_record(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    key: str,
    route: str,
    body_hash: str,
    response_status: int,
    response_body: Mapping[str, Any],
    created_by: uuid.UUID | None,
    ttl_seconds: int = DEFAULT_IDEMPOTENCY_TTL_SECONDS,
    now: datetime | None = None,
) -> IdempotencyRecord:
    """Insert an append-only idempotency record inside the caller's tenant transaction."""
    if ttl_seconds < 1:
        raise ValueError("ttl_seconds must be positive.")
    if response_status < 200 or response_status >= 300:
        raise ValueError("response_status must be a 2xx HTTP status code.")
    if not route.strip():
        raise ValueError("route must be non-blank.")

    created_at = _require_utc(now)
    expires_at = created_at + timedelta(seconds=ttl_seconds)
    record_id = uuid.uuid4()
    stmt = (
        insert(IdempotencyKey)
        .values(
            id=record_id,
            org_id=org_id,
            key=key,
            route=route,
            body_hash=body_hash,
            response_status=response_status,
            response_body=dict(response_body),
            expires_at=expires_at,
            created_at=created_at,
            created_by=created_by,
        )
        .returning(*_RECORD_COLUMNS)
    )
    row = conn.execute(stmt).one()
    return _row_to_record(row)
