import os
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select, update

from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.limits import RateLimit
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    hash_rate_limit_key,
    hash_token,
)
from app.core.tenancy import tenant_begin, tenant_connect
from app.main import create_app
from app.modules.identity.models import Membership, Organization, Session, User

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run PostgreSQL auth integration tests.")
    return url


def _make_app(engine: Engine) -> tuple[Settings, object]:
    settings = Settings(
        database_url=_app_url(),  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )
    return settings, create_app(settings=settings, engine=engine, startup_check=lambda _eng: None)


def _headers(client_ip: str = "198.51.100.77", csrf: str | None = None) -> dict[str, str]:
    headers = {
        "Origin": _ORIGIN,
        "X-Proxy-Secret": _PROXY_SECRET,
        "X-Client-IP": client_ip,
    }
    if csrf is not None:
        headers[CSRF_HEADER_NAME] = csrf
    return headers


def test_full_auth_lifecycle_and_rate_limit_on_postgres() -> None:
    engine = create_db_engine(_app_url())
    _, app = _make_app(engine)
    tag = uuid.uuid4().hex[:8]
    email = f"Auth.{tag}@Example.com"
    client_ip = f"198.51.100.{uuid.uuid4().int % 200 + 10}"
    rl_key = hash_rate_limit_key(_SECRET_KEY, "login", client_ip)
    fixed_now = datetime(2026, 12, 27, 12, 5, 0, tzinfo=UTC)
    user_id: uuid.UUID | None = None
    org_id: uuid.UUID | None = None
    try:
        with (
            patch("app.modules.identity.service._utc_now", return_value=fixed_now),
            TestClient(app, base_url=_ORIGIN) as client,  # type: ignore[arg-type]
        ):
            # 1. Register
            reg = client.post(
                "/api/v1/auth/register",
                headers=_headers(client_ip=client_ip),
                json={"email": email, "display_name": "Auth User", "password": _PW},
            )
            assert reg.status_code == 201
            reg_body = reg.json()
            user_id = uuid.UUID(reg_body["user"]["id"])
            org_id = uuid.UUID(reg_body["active_org_id"])
            assert reg_body["active_role"] == "owner"
            assert reg_body["active_org"]["name"] == "Auth User's workspace"
            raw_session = client.cookies.get(SESSION_COOKIE_NAME)
            csrf = client.cookies.get(CSRF_COOKIE_NAME)
            assert raw_session is not None and csrf is not None

            # Verify DB stores only hash (not raw token), Argon2id hash, and default org/owner.
            with engine.connect() as conn:
                stored_password_hash = conn.execute(
                    select(User.password_hash).where(User.id == user_id)
                ).scalar_one()
                assert stored_password_hash.startswith("$argon2id$")
                stored_token_hash = conn.execute(
                    select(Session.token_hash).where(Session.user_id == user_id)
                ).scalar_one()
                assert stored_token_hash == hash_token(raw_session)
                assert stored_token_hash != raw_session
                stored_active_org = conn.execute(
                    select(Session.active_org_id).where(Session.user_id == user_id)
                ).scalar_one()
                assert stored_active_org == org_id
            with tenant_connect(engine, org_id=org_id, user_id=user_id) as tenant_conn:
                stored_role = tenant_conn.execute(
                    select(Membership.role).where(
                        Membership.org_id == org_id,
                        Membership.user_id == user_id,
                    )
                ).scalar_one()
                assert stored_role == "owner"

            # 2. Case-insensitive duplicate registration rejected
            dup = client.post(
                "/api/v1/auth/register",
                headers=_headers(client_ip=client_ip),
                json={"email": email.lower(), "display_name": "Dup", "password": _PW},
            )
            assert dup.status_code == 409
            assert dup.json()["code"] == "email_already_exists"

            # 3. /me works while session active
            me_ok = client.get("/api/v1/auth/me", headers=_headers(client_ip=client_ip))
            assert me_ok.status_code == 200
            assert me_ok.json()["user"]["email"] == email.lower()

            # 4. Logout revokes session; /me fails afterward
            out = client.post(
                "/api/v1/auth/logout",
                headers=_headers(client_ip=client_ip, csrf=csrf),
            )
            assert out.status_code == 204
            client.cookies.set(SESSION_COOKIE_NAME, raw_session)
            assert (
                client.get("/api/v1/auth/me", headers=_headers(client_ip=client_ip)).status_code
                == 401
            )

            # 5. Login succeeds and returns a fresh session
            client.cookies.clear()
            login_ok = client.post(
                "/api/v1/auth/login",
                headers=_headers(client_ip=client_ip),
                json={"email": email.lower(), "password": _PW},
            )
            assert login_ok.status_code == 200
            fresh_session = client.cookies.get(SESSION_COOKIE_NAME)
            assert fresh_session is not None and fresh_session != raw_session

            # 6. Force-expire the session and confirm /me rejects it
            with engine.begin() as conn:
                conn.execute(
                    update(Session)
                    .where(Session.token_hash == hash_token(fresh_session))
                    .values(expires_at=fixed_now - timedelta(seconds=1))
                )
            assert (
                client.get("/api/v1/auth/me", headers=_headers(client_ip=client_ip)).status_code
                == 401
            )

            # 7. Remaining 9 failed logins consume the window; 11th returns 429
            for attempt in range(9):
                fail_res = client.post(
                    "/api/v1/auth/login",
                    headers={
                        **_headers(client_ip=client_ip),
                        "X-Forwarded-For": f"203.0.113.{attempt + 1}",
                    },
                    json={"email": email.lower(), "password": "wrong-password"},
                )
                assert fail_res.status_code == 401
                assert fail_res.json()["code"] == "invalid_credentials"

            limited = client.post(
                "/api/v1/auth/login",
                headers={**_headers(client_ip=client_ip), "X-Forwarded-For": "203.0.113.250"},
                json={"email": email.lower(), "password": _PW},
            )
            assert limited.status_code == 429
            assert limited.json()["code"] == "rate_limited"
            assert int(limited.headers["retry-after"]) >= 1
    finally:
        if org_id is not None:
            with tenant_begin(engine, org_id=org_id) as conn:
                conn.execute(delete(Organization).where(Organization.id == org_id))
        with engine.begin() as conn:
            if user_id is not None:
                conn.execute(delete(User).where(User.id == user_id))
            conn.execute(delete(RateLimit).where(RateLimit.key_hash == rl_key))
        engine.dispose()
