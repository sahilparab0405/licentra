import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import Diagnostic, UniqueViolation
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE, ProblemError
from app.core.limits import RateLimitResult
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    hash_password,
    hash_token,
)
from app.main import create_app
from app.modules.identity import repository, service
from app.modules.identity.repository import ActiveSessionRecord, UserRecord

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_PROXY_SECRET = "test-proxy-shared-secret"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"


def _make_settings(
    *,
    profile: str = "full",
    registration_enabled: bool = True,
    proxy_secret: str | None = _PROXY_SECRET,
    secret_key: str | None = _SECRET_KEY,
    app_origin: str = _ORIGIN,
) -> Settings:
    if profile == "demo":
        return Settings(
            database_url=_DB_URL,  # type: ignore[arg-type]
            deployment_profile="demo",
            app_origin=app_origin,
            demo_enabled=True,
            uploads_enabled=False,
            registration_enabled=False,
            ai_provider="fixture",
            proxy_shared_secret=proxy_secret,  # type: ignore[arg-type]
            secret_key=secret_key,  # type: ignore[arg-type]
        )
    if profile == "full":
        return Settings(
            database_url=_DB_URL,  # type: ignore[arg-type]
            deployment_profile="full",
            app_origin=app_origin,
            demo_enabled=False,
            uploads_enabled=True,
            registration_enabled=registration_enabled,
            ai_provider="disabled",
            proxy_shared_secret=proxy_secret,  # type: ignore[arg-type]
            secret_key=secret_key,  # type: ignore[arg-type]
        )
    return Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="local",
        app_origin=app_origin,
        registration_enabled=registration_enabled,
        proxy_shared_secret=proxy_secret,  # type: ignore[arg-type]
        secret_key=secret_key,  # type: ignore[arg-type]
    )


def _fake_engine() -> MagicMock:
    engine = MagicMock(spec=Engine)
    fake_conn = MagicMock()

    @contextmanager
    def _ctx():  # type: ignore[no-untyped-def]
        yield fake_conn

    engine.begin.side_effect = _ctx
    engine.connect.side_effect = _ctx
    return engine


def _headers(
    *,
    origin: str | None = _ORIGIN,
    proxy_secret: str | None = _PROXY_SECRET,
    client_ip: str | None = "198.51.100.10",
    csrf: str | None = None,
) -> dict[str, str]:
    result: dict[str, str] = {}
    if origin is not None:
        result["Origin"] = origin
    if proxy_secret is not None:
        result["X-Proxy-Secret"] = proxy_secret
    if client_ip is not None:
        result["X-Client-IP"] = client_ip
    if csrf is not None:
        result[CSRF_HEADER_NAME] = csrf
    return result


def _allowed_rate_limit(count: int = 1) -> RateLimitResult:
    return RateLimitResult(
        allowed=True,
        count=count,
        limit=10,
        window_start=datetime(2026, 12, 27, 12, 0, tzinfo=UTC),
        retry_after_seconds=600,
    )


def test_register_success_sets_secure_cookies_and_hides_secrets() -> None:
    app = create_app(
        settings=_make_settings(profile="full"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    created_hashes: list[str] = []

    def fake_create_session(_conn: object, **kwargs: object) -> None:
        created_hashes.append(str(kwargs["token_hash"]))

    with (
        patch("app.modules.identity.repository.create_user") as mock_create_user,
        patch("app.modules.identity.repository.create_organization") as mock_create_org,
        patch("app.modules.identity.repository.create_membership") as mock_create_mem,
        patch("app.modules.identity.repository.create_session", side_effect=fake_create_session),
        patch("app.modules.identity.repository.update_session_active_org") as mock_set_org,
        TestClient(app) as client,
    ):
        res = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={"email": "  Alice@Example.COM ", "display_name": "  Alice  ", "password": _PW},
        )

    assert res.status_code == 201
    body = res.json()
    assert body["user"]["email"] == "alice@example.com"
    assert body["user"]["display_name"] == "Alice"
    assert body["active_org_id"] is not None
    assert body["active_role"] == "owner"
    assert body["active_org"]["name"] == "Alice's workspace"
    assert mock_create_org.call_count == 1
    assert mock_create_mem.call_count == 1
    assert mock_set_org.call_count == 1
    assert "password" not in res.text
    assert "password_hash" not in res.text

    cookies = res.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith(f"{SESSION_COOKIE_NAME}="))
    csrf_cookie = next(c for c in cookies if c.startswith(f"{CSRF_COOKIE_NAME}="))
    assert "HttpOnly" in session_cookie
    assert "Secure" in session_cookie
    assert "SameSite=lax" in session_cookie
    assert "HttpOnly" not in csrf_cookie
    assert "Secure" in csrf_cookie

    raw_token = client.cookies.get(SESSION_COOKIE_NAME)
    assert raw_token is not None
    assert raw_token not in res.text
    assert created_hashes == [hash_token(raw_token)]
    assert mock_create_user.call_args.kwargs["password_hash"].startswith("$argon2id$")


def _make_unique_violation(constraint_name: str) -> UniqueViolation:
    class _FakeDiag:
        def __init__(self, name: str) -> None:
            self.constraint_name = name

    class _FakeUniqueViolation(UniqueViolation):
        def __init__(self, name: str) -> None:
            super().__init__(f"duplicate key violates {name}")
            self._fake_diag = _FakeDiag(name)

        @property
        def diag(self) -> Diagnostic:
            return cast(Diagnostic, self._fake_diag)

    return _FakeUniqueViolation(constraint_name)


def test_register_duplicate_email_returns_409_problem_json() -> None:
    app = create_app(
        settings=_make_settings(profile="full"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    orig = _make_unique_violation("uq_users_email")
    with (
        patch(
            "app.modules.identity.repository.create_user",
            side_effect=IntegrityError("insert", {}, orig),
        ),
        TestClient(app) as client,
    ):
        res = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={"email": "alice@example.com", "display_name": "Alice", "password": _PW},
        )

    assert res.status_code == 409
    assert res.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert res.json()["code"] == "email_already_exists"
    assert _PW not in res.text


def test_register_unrelated_integrity_error_returns_safe_500() -> None:
    app = create_app(
        settings=_make_settings(profile="full"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    orig = _make_unique_violation("uq_sessions_token_hash")
    with (
        patch("app.modules.identity.repository.create_user"),
        patch("app.modules.identity.repository.create_organization"),
        patch("app.modules.identity.repository.create_membership"),
        patch(
            "app.modules.identity.repository.create_session",
            side_effect=IntegrityError("insert into sessions ...", {"secret": "db-detail"}, orig),
        ),
        TestClient(app) as client,
    ):
        res = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={"email": "alice@example.com", "display_name": "Alice", "password": _PW},
        )

    assert res.status_code == 500
    assert res.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert res.json()["code"] == "internal_error"
    assert "uq_sessions_token_hash" not in res.text
    assert "db-detail" not in res.text
    assert _PW not in res.text


def test_register_disabled_in_demo_profile() -> None:
    app = create_app(
        settings=_make_settings(profile="demo"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={"email": "alice@example.com", "display_name": "Alice", "password": _PW},
        )
    assert res.status_code == 403
    assert res.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert res.json()["code"] == "registration_disabled"


def test_demo_login_sets_24h_cookie_max_age() -> None:
    app = create_app(
        settings=_make_settings(profile="demo"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    user = SimpleNamespace(
        id=uuid.uuid4(),
        email="demo@example.com",
        display_name="Demo User",
        password_hash=hash_password(_PW),
        is_active=True,
    )
    with (
        patch(
            "app.modules.identity.service.consume_rate_limit", return_value=_allowed_rate_limit()
        ),
        patch("app.modules.identity.repository.get_user_by_email", return_value=user),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[]),
        patch("app.modules.identity.repository.create_session"),
        TestClient(app) as client,
    ):
        res = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={"email": "demo@example.com", "password": _PW},
        )

    assert res.status_code == 200
    cookies = res.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith(f"{SESSION_COOKIE_NAME}="))
    csrf_cookie = next(c for c in cookies if c.startswith(f"{CSRF_COOKIE_NAME}="))
    assert "Max-Age=86400" in session_cookie
    assert "Secure" in session_cookie
    assert "HttpOnly" in session_cookie
    assert "Max-Age=86400" in csrf_cookie
    assert "Secure" in csrf_cookie


def test_register_validation_rejects_bad_input_without_echoing_password() -> None:
    app = create_app(
        settings=_make_settings(profile="full"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    with TestClient(app) as client:
        bad_email = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={"email": "not-an-email", "display_name": "Alice", "password": _PW},
        )
        short_pw = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={"email": "alice@example.com", "display_name": "Alice", "password": "short"},
        )
        extra_field = client.post(
            "/api/v1/auth/register",
            headers=_headers(),
            json={
                "email": "alice@example.com",
                "display_name": "Alice",
                "password": _PW,
                "role": "owner",
            },
        )
    for res in (bad_email, short_pw, extra_field):
        assert res.status_code == 422
        assert res.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        assert res.json()["code"] == "validation_error"
        assert _PW not in res.text
        assert "short" not in res.text


def test_login_success_rehash_and_separate_rate_limit_transaction() -> None:
    engine = _fake_engine()
    app = create_app(
        settings=_make_settings(profile="full"),
        engine=engine,
        startup_check=lambda _eng: None,
    )
    user = SimpleNamespace(
        id=uuid.uuid4(),
        email="alice@example.com",
        display_name="Alice",
        password_hash=hash_password(_PW),
        is_active=True,
    )
    with (
        patch(
            "app.modules.identity.service.consume_rate_limit", return_value=_allowed_rate_limit()
        ),
        patch("app.modules.identity.repository.get_user_by_email", return_value=user),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[]),
        patch("app.modules.identity.service.needs_rehash", return_value=True),
        patch("app.modules.identity.repository.update_user_password_hash") as mock_rehash,
        patch("app.modules.identity.repository.create_session") as mock_session,
        TestClient(app) as client,
    ):
        res = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={"email": "Alice@Example.com", "password": _PW},
        )

    assert res.status_code == 200
    assert res.json()["user"]["email"] == "alice@example.com"
    assert mock_rehash.call_count == 1
    assert mock_session.call_count == 1
    # Rate-limit commit and session-create commit run in two separate transactions.
    assert engine.begin.call_count == 2


@pytest.mark.parametrize("case", ["unknown", "inactive", "wrong_password"])
def test_login_failures_return_generic_401(case: str) -> None:
    app = create_app(
        settings=_make_settings(profile="full"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    user = (
        None
        if case == "unknown"
        else SimpleNamespace(
            id=uuid.uuid4(),
            email="alice@example.com",
            display_name="Alice",
            password_hash=hash_password(_PW),
            is_active=(case != "inactive"),
        )
    )
    with (
        patch(
            "app.modules.identity.service.consume_rate_limit", return_value=_allowed_rate_limit()
        ),
        patch("app.modules.identity.repository.get_user_by_email", return_value=user),
        patch("app.modules.identity.service.dummy_verify_password") as mock_dummy,
        TestClient(app) as client,
    ):
        res = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={
                "email": "alice@example.com",
                "password": "wrong-password" if case == "wrong_password" else _PW,
            },
        )

    assert res.status_code == 401
    assert res.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert res.json()["code"] == "invalid_credentials"
    assert res.json()["title"] == "Invalid email or password"
    assert mock_dummy.call_count == (0 if case == "wrong_password" else 1)


def test_login_rate_limit_returns_429_without_hashing() -> None:
    blocked = RateLimitResult(
        allowed=False,
        count=11,
        limit=10,
        window_start=datetime(2026, 12, 27, 12, 0, tzinfo=UTC),
        retry_after_seconds=420,
    )
    app = create_app(
        settings=_make_settings(profile="full"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    with (
        patch("app.modules.identity.service.consume_rate_limit", return_value=blocked),
        patch("app.modules.identity.service.verify_password") as mock_verify,
        patch("app.modules.identity.service.dummy_verify_password") as mock_dummy,
        TestClient(app) as client,
    ):
        res = client.post(
            "/api/v1/auth/login",
            headers=_headers(),
            json={"email": "alice@example.com", "password": _PW},
        )

    assert res.status_code == 429
    assert res.headers["retry-after"] == "420"
    assert res.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert res.json()["code"] == "rate_limited"
    mock_verify.assert_not_called()
    mock_dummy.assert_not_called()


def test_me_and_logout_enforce_session_origin_and_csrf() -> None:
    raw_token = "o" * 43
    token_hash = hash_token(raw_token)
    csrf_token = generate_csrf_token(_SECRET_KEY, token_hash)
    record = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=token_hash,
        active_org_id=None,
        expires_at=datetime.now(UTC) + timedelta(hours=24),
        user_id=uuid.uuid4(),
        email="alice@example.com",
        display_name="Alice",
        is_active=True,
    )
    app = create_app(
        settings=_make_settings(profile="full"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash", return_value=record
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[]),
        patch("app.modules.identity.repository.revoke_session") as mock_revoke,
        TestClient(app) as client,
    ):
        # Unauthenticated /me
        assert client.get("/api/v1/auth/me", headers=_headers(origin=None)).status_code == 401

        # Authenticated /me
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        me_res = client.get("/api/v1/auth/me", headers=_headers(origin=None))
        assert me_res.status_code == 200
        assert me_res.json()["csrf_token"] == csrf_token

        # Bad Origin rejected on logout
        bad_origin = client.post(
            "/api/v1/auth/logout",
            headers=_headers(origin="https://evil.example", csrf=csrf_token),
        )
        assert bad_origin.status_code == 403
        assert bad_origin.json()["code"] == "origin_not_allowed"

        # Missing CSRF rejected on logout
        missing_csrf = client.post("/api/v1/auth/logout", headers=_headers())
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "csrf_invalid"

        # Valid logout revokes session and clears both cookies
        client.cookies.set(CSRF_COOKIE_NAME, csrf_token)
        ok_logout = client.post("/api/v1/auth/logout", headers=_headers(csrf=csrf_token))
        assert ok_logout.status_code == 204
        assert mock_revoke.call_count == 1
        cleared = ok_logout.headers.get_list("set-cookie")
        assert any(c.startswith(f"{SESSION_COOKIE_NAME}=") and "Max-Age=0" in c for c in cleared)
        assert any(c.startswith(f"{CSRF_COOKIE_NAME}=") and "Max-Age=0" in c for c in cleared)


def test_inactive_user_and_missing_secret_key_and_proxy_guard() -> None:
    # Inactive user session fails /me
    inactive_record = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=hash_token("x" * 43),
        active_org_id=None,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        user_id=uuid.uuid4(),
        email="alice@example.com",
        display_name="Alice",
        is_active=False,
    )
    app_full = create_app(
        settings=_make_settings(profile="full"),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=inactive_record,
        ),
        TestClient(app_full) as client,
    ):
        # Proxy secret still enforced before auth routing.
        no_proxy = client.post("/api/v1/auth/login", json={"email": "a@b.co", "password": "x"})
        assert no_proxy.status_code == 403
        assert no_proxy.json() == {"error": "forbidden"}

        # Missing Origin rejected on login.
        no_origin = client.post(
            "/api/v1/auth/login",
            headers=_headers(origin=None),
            json={"email": "a@b.co", "password": "x"},
        )
        assert no_origin.status_code == 403
        assert no_origin.json()["code"] == "origin_not_allowed"

        client.cookies.set(SESSION_COOKIE_NAME, "x" * 43)
        inactive_me = client.get("/api/v1/auth/me", headers=_headers(origin=None))
        assert inactive_me.status_code == 401
        assert inactive_me.json()["code"] == "unauthenticated"

    # Local profile without SECRET_KEY fails closed with 503.
    app_local = create_app(
        settings=_make_settings(
            profile="local",
            proxy_secret=None,
            secret_key=None,
            app_origin="http://localhost:5173",
        ),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    with TestClient(app_local) as client:
        res = client.post(
            "/api/v1/auth/register",
            headers={"Origin": "http://localhost:5173"},
            json={"email": "a@example.com", "display_name": "A", "password": _PW},
        )
    assert res.status_code == 503
    assert res.json()["code"] == "auth_not_configured"


def test_argon2_semaphore_saturation_returns_503() -> None:
    held = [service._argon2_semaphore.acquire(blocking=False) for _ in range(2)]
    assert all(held)
    try:
        with patch.object(service, "_ARGON2_ACQUIRE_TIMEOUT_SECONDS", 0.01):
            with pytest.raises(ProblemError) as exc_info:
                service._run_with_argon2_slot(lambda: "never")
        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "service_busy"
    finally:
        for _ in held:
            service._argon2_semaphore.release()


def test_get_user_by_email_returns_user_record_from_core_row() -> None:
    uid = uuid.uuid4()
    conn = MagicMock()
    conn.execute.return_value.one_or_none.return_value = (
        uid,
        "alice@example.com",
        "Alice",
        "$argon2id$fake",
        True,
    )
    record = repository.get_user_by_email(conn, "alice@example.com")
    assert record == UserRecord(
        id=uid,
        email="alice@example.com",
        display_name="Alice",
        password_hash="$argon2id$fake",
        is_active=True,
    )
    assert record is not None
    assert record.password_hash == "$argon2id$fake"

    conn.execute.return_value.one_or_none.return_value = None
    assert repository.get_user_by_email(conn, "missing@example.com") is None
