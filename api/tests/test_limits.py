from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy import Connection, Table

from app.core.config import (
    DEFAULT_SESSION_TTL_SECONDS,
    DEMO_SESSION_TTL_SECONDS,
    Settings,
)
from app.core.limits import (
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
    LOGIN_RATE_LIMIT_WINDOW_SECONDS,
    RateLimit,
    cleanup_expired_rate_limits,
    compute_window_start,
    consume_rate_limit,
    seconds_until_window_reset,
)
from app.core.security import hash_rate_limit_key

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_PROXY_SECRET = "test-proxy-shared-secret"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"


def test_compute_window_start_buckets_fixed_15_min_utc() -> None:
    t1 = datetime(2026, 12, 27, 10, 14, 59, tzinfo=UTC)
    t2 = datetime(2026, 12, 27, 10, 15, 0, tzinfo=UTC)
    ist = timezone(timedelta(hours=5, minutes=30))
    t3 = t2.astimezone(ist)

    assert compute_window_start(t1) == datetime(2026, 12, 27, 10, 0, 0, tzinfo=UTC)
    assert compute_window_start(t2) == datetime(2026, 12, 27, 10, 15, 0, tzinfo=UTC)
    assert compute_window_start(t3) == datetime(2026, 12, 27, 10, 15, 0, tzinfo=UTC)


def test_seconds_until_window_reset_bounds() -> None:
    start = datetime(2026, 12, 27, 10, 0, 0, tzinfo=UTC)
    end_minus_1 = datetime(2026, 12, 27, 10, 14, 59, 900000, tzinfo=UTC)
    assert seconds_until_window_reset(start) == LOGIN_RATE_LIMIT_WINDOW_SECONDS
    assert seconds_until_window_reset(end_minus_1) == 1


def test_rate_limit_validation_guards() -> None:
    conn = MagicMock(spec=Connection)
    naive = datetime(2026, 12, 27, 10, 0, 0)
    with pytest.raises(ValueError):
        compute_window_start(naive)
    with pytest.raises(ValueError):
        compute_window_start(datetime.now(UTC), window_seconds=0)
    with pytest.raises(ValueError):
        consume_rate_limit(conn, secret_key=_SECRET_KEY, namespace="login", identifier="1", limit=0)
    with pytest.raises(ValueError):
        consume_rate_limit(
            conn,
            secret_key=_SECRET_KEY,
            namespace="login",
            identifier="1",
            window_seconds=0,
        )
    with pytest.raises(ValueError):
        cleanup_expired_rate_limits(conn, older_than_seconds=0)
    with pytest.raises(ValueError):
        cleanup_expired_rate_limits(conn, older_than_seconds=LOGIN_RATE_LIMIT_WINDOW_SECONDS - 1)


def test_rate_limit_pk_name_and_cleanup_min_boundary() -> None:
    table = RateLimit.__table__
    assert isinstance(table, Table)
    assert table.primary_key.name == "pk_rate_limits"

    conn = MagicMock(spec=Connection)
    conn.execute.return_value.rowcount = 2
    deleted = cleanup_expired_rate_limits(
        conn,
        older_than_seconds=LOGIN_RATE_LIMIT_WINDOW_SECONDS,
        now=datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC),
    )
    assert deleted == 2
    conn.execute.assert_called_once()


def test_consume_rate_limit_hashes_ip_and_evaluates_boundary() -> None:
    raw_ip = "203.0.113.55"
    expected_hash = hash_rate_limit_key(_SECRET_KEY, "login", raw_ip)
    now = datetime(2026, 12, 27, 10, 7, 30, tzinfo=UTC)

    conn = MagicMock(spec=Connection)
    conn.execute.return_value.scalar_one.side_effect = [10, 11]

    tenth = consume_rate_limit(
        conn,
        secret_key=_SECRET_KEY,
        namespace="login",
        identifier=raw_ip,
        now=now,
    )
    eleventh = consume_rate_limit(
        conn,
        secret_key=_SECRET_KEY,
        namespace="login",
        identifier=raw_ip,
        now=now,
    )

    assert tenth.allowed is True
    assert tenth.count == 10
    assert tenth.limit == LOGIN_RATE_LIMIT_MAX_ATTEMPTS
    assert eleventh.allowed is False
    assert eleventh.count == 11
    assert 1 <= eleventh.retry_after_seconds <= LOGIN_RATE_LIMIT_WINDOW_SECONDS

    stmt = conn.execute.call_args_list[0].args[0]
    compiled_params = stmt.compile().params
    assert expected_hash in compiled_params.values()
    assert raw_ip not in [str(v) for v in compiled_params.values()]


def test_session_ttl_settings_rules() -> None:
    local_default = Settings(database_url=_DB_URL, deployment_profile="local")  # type: ignore[arg-type]
    assert local_default.effective_session_ttl_seconds == DEFAULT_SESSION_TTL_SECONDS

    local_custom = Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="local",
        session_ttl_seconds=3600,
    )
    assert local_custom.effective_session_ttl_seconds == 3600

    demo_default = Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="demo",
        demo_enabled=True,
        uploads_enabled=False,
        registration_enabled=False,
        ai_provider="fixture",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )
    assert demo_default.effective_session_ttl_seconds == DEMO_SESSION_TTL_SECONDS

    with pytest.raises(ValidationError):
        Settings(
            database_url=_DB_URL,  # type: ignore[arg-type]
            deployment_profile="demo",
            demo_enabled=True,
            uploads_enabled=False,
            registration_enabled=False,
            ai_provider="fixture",
            proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
            secret_key=_SECRET_KEY,  # type: ignore[arg-type]
            session_ttl_seconds=DEMO_SESSION_TTL_SECONDS + 1,
        )

    with pytest.raises(ValidationError):
        Settings(
            database_url=_DB_URL,  # type: ignore[arg-type]
            deployment_profile="local",
            session_ttl_seconds=30,
        )
