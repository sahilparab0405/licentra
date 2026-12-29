import base64
import json
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy.dialects import postgresql

from app.core.errors import ProblemError
from app.core.pagination import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    MIN_PAGE_LIMIT,
    Cursor,
    build_cursor_page,
    decode_cursor,
    encode_cursor,
    keyset_desc_filter,
    normalize_limit,
)
from app.modules.audit.models import AuditEvent


def _b64(raw: str | bytes) -> str:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def test_encode_decode_round_trip_normalizes_to_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    ts = datetime(2026, 12, 29, 12, 30, 15, 123456, tzinfo=ist)
    item_id = uuid.uuid4()

    token = encode_cursor(ts, item_id)
    decoded = decode_cursor(token)

    assert decoded == Cursor(created_at=ts.astimezone(UTC), id=item_id)
    assert decoded.created_at.utcoffset() == timedelta(0)


def test_encode_cursor_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        encode_cursor(datetime(2026, 12, 29, 12, 0, 0), uuid.uuid4())


@pytest.mark.parametrize(
    "bad_cursor",
    [
        "",
        "   ",
        "not-valid-base64!!!",
        "a" * 513,
        " " + _b64('{"t":"2026-12-29T00:00:00+00:00","id":"00000000-0000-0000-0000-000000000001"}'),
        _b64(b"\xff\xfe"),
        _b64("not-json"),
        _b64("[]"),
        _b64("{}"),
        _b64('{"t":"2026-12-29T00:00:00+00:00"}'),
        _b64('{"id":"00000000-0000-0000-0000-000000000001"}'),
        _b64('{"t":"2026-12-29T00:00:00+00:00","id":"00000000-0000-0000-0000-000000000001","x":1}'),
        _b64('{"t":123,"id":"00000000-0000-0000-0000-000000000001"}'),
        _b64('{"t":"2026-12-29T00:00:00+00:00","id":123}'),
        _b64('{"t":"2026-12-29T00:00:00","id":"00000000-0000-0000-0000-000000000001"}'),
        _b64('{"t":"not-a-timestamp","id":"00000000-0000-0000-0000-000000000001"}'),
        _b64('{"t":"2026-12-29T00:00:00+00:00","id":"not-a-uuid"}'),
        _b64('{"t":"2026-12-29T00:00:00+00:00","id":" 00000000-0000-0000-0000-000000000001 "}'),
        _b64(json.dumps({"t": " 2026-12-29T00:00:00+00:00", "id": str(uuid.uuid4())})),
    ],
)
def test_decode_cursor_rejects_malformed_inputs_with_400(bad_cursor: str) -> None:
    with pytest.raises(ProblemError) as exc_info:
        decode_cursor(bad_cursor)
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "invalid_cursor"


def test_normalize_limit_bounds() -> None:
    assert DEFAULT_PAGE_LIMIT == 50
    assert normalize_limit(MIN_PAGE_LIMIT) == 1
    assert normalize_limit(MAX_PAGE_LIMIT) == 100
    assert normalize_limit(25) == 25

    for bad in (0, -1, 101, 1000):
        with pytest.raises(ProblemError) as exc_info:
            normalize_limit(bad)
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "invalid_limit"

    with pytest.raises(ProblemError) as exc_bool:
        normalize_limit(True)
    assert exc_bool.value.status_code == 400


def test_keyset_desc_filter_compiles_descending_tuple_comparison() -> None:
    ts = datetime(2026, 12, 29, 10, 0, 0, tzinfo=UTC)
    item_id = uuid.uuid4()
    clause = keyset_desc_filter(AuditEvent.created_at, AuditEvent.id, Cursor(ts, item_id))
    compiled = str(clause.compile(dialect=postgresql.dialect()))  # type: ignore[no-untyped-call]
    assert "(audit_events.created_at, audit_events.id) <" in compiled


def test_build_cursor_page_tie_breaking_and_next_cursor() -> None:
    shared_ts = datetime(2026, 12, 29, 10, 0, 0, tzinfo=UTC)
    id_high = uuid.UUID("00000000-0000-0000-0000-000000000003")
    id_mid = uuid.UUID("00000000-0000-0000-0000-000000000002")
    id_low = uuid.UUID("00000000-0000-0000-0000-000000000001")
    rows = [(shared_ts, id_high), (shared_ts, id_mid), (shared_ts, id_low)]

    page1 = build_cursor_page(
        rows,
        limit=2,
        key_fn=lambda r: r,
        serialize=lambda r: str(r[1]),
    )
    assert page1.items == [str(id_high), str(id_mid)]
    assert page1.next_cursor is not None
    decoded = decode_cursor(page1.next_cursor)
    assert decoded == Cursor(created_at=shared_ts, id=id_mid)

    # Exact fit -> no next cursor.
    page2 = build_cursor_page(
        rows[2:],
        limit=2,
        key_fn=lambda r: r,
        serialize=lambda r: str(r[1]),
    )
    assert page2.items == [str(id_low)]
    assert page2.next_cursor is None
