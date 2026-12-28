"""Transaction-local PostgreSQL tenant context helpers (SQLAlchemy Core).

Why transaction-local settings are mandatory:
- Licentra's RLS policies (introduced in migration 0003) read
  ``NULLIF(current_setting('app.org_id', true), '')::uuid`` and
  ``NULLIF(current_setting('app.user_id', true), '')::uuid``.
- Using ``set_config(..., true)`` scopes both settings strictly to the active
  transaction so they reset automatically on ``COMMIT``, ``ROLLBACK``, or
  exception and cannot leak across pooled connections (including Neon's
  transaction-mode pooler).
- Never use session-level ``SET``. Never store tenant context in module globals
  or ``ContextVar`` state.

Important:
- Every tenant-scoped database transaction must establish the appropriate
  context via :func:`tenant_begin` (for writes) or :func:`tenant_connect`
  (for read-only operations) before running tenant queries.
- These helpers alone do NOT enable Row-Level Security or protect tables until
  migration ``0003`` enables and forces RLS with matching policies.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, text

ORG_CONTEXT_SETTING = "app.org_id"
USER_CONTEXT_SETTING = "app.user_id"

_SET_ORG_CONTEXT_SQL = text("SELECT set_config('app.org_id', :value, true)")
_SET_USER_CONTEXT_SQL = text("SELECT set_config('app.user_id', :value, true)")


def normalize_context_id(
    value: uuid.UUID | str | None,
    *,
    name: str = "context_id",
) -> str:
    """Normalize a UUID context value to canonical lowercase string or ``''``.

    ``None`` becomes ``""`` (which RLS policies convert back to ``NULL`` via
    ``NULLIF(..., '')``). Non-UUID strings (including blank, padded, or
    malformed values) and non-string/non-UUID objects raise ``ValueError``.
    """
    if value is None:
        return ""
    if isinstance(value, uuid.UUID):
        return str(value)
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a UUID, valid UUID string, or None.")
    if not value or value != value.strip():
        raise ValueError(f"{name} must be a valid canonical UUID string without whitespace.")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise ValueError(f"{name} is not a valid UUID.") from exc
    return str(parsed)


def apply_transaction_context(
    conn: Connection,
    *,
    org_id: uuid.UUID | str | None = None,
    user_id: uuid.UUID | str | None = None,
) -> None:
    """Apply transaction-local ``app.org_id`` and ``app.user_id`` on ``conn``.

    The caller must already be inside an active transaction. This function
    validates both values before issuing any SQL, uses strictly parameterized
    ``set_config(..., true)`` statements, and never commits or rolls back.
    """
    org_value = normalize_context_id(org_id, name=ORG_CONTEXT_SETTING)
    user_value = normalize_context_id(user_id, name=USER_CONTEXT_SETTING)

    conn.execute(_SET_ORG_CONTEXT_SQL, {"value": org_value})
    conn.execute(_SET_USER_CONTEXT_SQL, {"value": user_value})


@contextmanager
def tenant_begin(
    engine: Engine,
    *,
    org_id: uuid.UUID | str | None = None,
    user_id: uuid.UUID | str | None = None,
) -> Iterator[Connection]:
    """Open a write transaction with transaction-local tenant/user context.

    Validates both IDs before acquiring a connection, opens ``engine.begin()``,
    sets ``app.org_id`` and ``app.user_id`` via ``set_config(..., true)`` as the
    first SQL statements, and yields the active ``Connection``. Commit on normal
    exit and rollback on exception are owned solely by ``engine.begin()``.
    """
    org_value = normalize_context_id(org_id, name=ORG_CONTEXT_SETTING)
    user_value = normalize_context_id(user_id, name=USER_CONTEXT_SETTING)

    with engine.begin() as conn:
        conn.execute(_SET_ORG_CONTEXT_SQL, {"value": org_value})
        conn.execute(_SET_USER_CONTEXT_SQL, {"value": user_value})
        yield conn


@contextmanager
def tenant_connect(
    engine: Engine,
    *,
    org_id: uuid.UUID | str | None = None,
    user_id: uuid.UUID | str | None = None,
) -> Iterator[Connection]:
    """Open a read-only transaction with transaction-local tenant/user context.

    Validates both IDs before acquiring a connection, opens ``engine.connect()``,
    starts an explicit transaction, applies both ``set_config(..., true)``
    settings as the first SQL statements, and yields the active ``Connection``.

    Transaction ownership: exiting this context manager **never** silently
    commits caller work. If the transaction is still active on exit (normal
    return or exception), it is explicitly rolled back before the connection is
    closed and returned to the pool. Use :func:`tenant_begin` for writes.
    """
    org_value = normalize_context_id(org_id, name=ORG_CONTEXT_SETTING)
    user_value = normalize_context_id(user_id, name=USER_CONTEXT_SETTING)

    with engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.execute(_SET_ORG_CONTEXT_SQL, {"value": org_value})
            conn.execute(_SET_USER_CONTEXT_SQL, {"value": user_value})
            yield conn
        finally:
            if tx.is_active:
                tx.rollback()
