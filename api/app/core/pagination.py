"""Reusable keyset cursor pagination helpers (created_at DESC, id DESC)."""

import base64
import binascii
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import tuple_
from sqlalchemy.sql.elements import ColumnElement, SQLColumnExpression

from app.core.errors import ProblemError

DEFAULT_PAGE_LIMIT = 50
MIN_PAGE_LIMIT = 1
MAX_PAGE_LIMIT = 100
_MAX_CURSOR_LENGTH = 512


@dataclass(frozen=True, slots=True)
class Cursor:
    created_at: datetime
    id: uuid.UUID


class CursorPage[T](BaseModel):
    items: list[T]
    next_cursor: str | None = None


def normalize_limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < MIN_PAGE_LIMIT or limit > MAX_PAGE_LIMIT:
        raise ProblemError(
            status_code=400,
            code="invalid_limit",
            title="Invalid page limit",
            detail=f"Limit must be between {MIN_PAGE_LIMIT} and {MAX_PAGE_LIMIT}.",
        )
    return limit


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Cursor timestamps must be timezone-aware.")
    return value.astimezone(UTC)


def encode_cursor(created_at: datetime, item_id: uuid.UUID) -> str:
    """Encode a timezone-aware timestamp (normalized to UTC) and UUID as an opaque cursor."""
    payload = {"t": _to_utc(created_at).isoformat(), "id": str(item_id)}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _invalid_cursor() -> ProblemError:
    return ProblemError(
        status_code=400,
        code="invalid_cursor",
        title="Invalid pagination cursor",
    )


def decode_cursor(raw: str) -> Cursor:
    """Decode and strictly validate an opaque cursor produced by :func:`encode_cursor`."""
    if not raw or len(raw) > _MAX_CURSOR_LENGTH or raw != raw.strip():
        raise _invalid_cursor()
    padding_len = (-len(raw)) % 4
    padded = raw + ("=" * padding_len)
    try:
        decoded_bytes = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
        parsed: Any = json.loads(decoded_bytes.decode("utf-8"))
    except (UnicodeEncodeError, UnicodeDecodeError, binascii.Error, ValueError):
        raise _invalid_cursor() from None

    if not isinstance(parsed, dict) or set(parsed.keys()) != {"t", "id"}:
        raise _invalid_cursor()

    raw_ts = parsed["t"]
    raw_id = parsed["id"]
    if not isinstance(raw_ts, str) or not isinstance(raw_id, str):
        raise _invalid_cursor()
    if not raw_ts or raw_ts != raw_ts.strip() or not raw_id or raw_id != raw_id.strip():
        raise _invalid_cursor()

    try:
        ts = datetime.fromisoformat(raw_ts)
    except ValueError:
        raise _invalid_cursor() from None
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise _invalid_cursor()

    try:
        item_id = uuid.UUID(raw_id)
    except ValueError:
        raise _invalid_cursor() from None

    return Cursor(created_at=ts.astimezone(UTC), id=item_id)


def keyset_desc_filter(
    created_at_col: SQLColumnExpression[datetime],
    id_col: SQLColumnExpression[uuid.UUID],
    cursor: Cursor,
) -> ColumnElement[bool]:
    """Return SQL tuple predicate for deterministic ``ORDER BY created_at DESC, id DESC``."""
    return tuple_(created_at_col, id_col) < (cursor.created_at, cursor.id)


def build_cursor_page[RowT, ItemT](
    rows: Sequence[RowT],
    *,
    limit: int,
    key_fn: Callable[[RowT], tuple[datetime, uuid.UUID]],
    serialize: Callable[[RowT], ItemT],
) -> CursorPage[ItemT]:
    """Build a :class:`CursorPage` from up to ``limit + 1`` ordered rows."""
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = [serialize(row) for row in page_rows]
    next_cursor: str | None = None
    if has_more and page_rows:
        last_ts, last_id = key_fn(page_rows[-1])
        next_cursor = encode_cursor(last_ts, last_id)
    return CursorPage[ItemT](items=items, next_cursor=next_cursor)
