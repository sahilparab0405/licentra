from collections.abc import Awaitable, Callable
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.core.config import Settings
from app.main import create_app

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_PROXY_SECRET = "s3cr3t-proxy-token-value"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"


def _make_protected_app(*, proxy_secret: str | None = _PROXY_SECRET) -> FastAPI:
    settings = Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="demo" if proxy_secret else "local",
        demo_enabled=bool(proxy_secret),
        uploads_enabled=not bool(proxy_secret),
        registration_enabled=not bool(proxy_secret),
        ai_provider="fixture" if proxy_secret else "disabled",
        proxy_shared_secret=proxy_secret,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY if proxy_secret else None,  # type: ignore[arg-type]
    )
    fake_engine = MagicMock(spec=Engine)
    app = create_app(settings=settings, engine=fake_engine, startup_check=lambda _eng: None)

    @app.get("/_test/client-ip")
    def read_client_ip(request: Request) -> dict[str, str | None]:
        return {"client_ip": request.state.client_ip}

    return app


def test_exact_get_healthz_allowed_without_secret_and_ignores_client_ip() -> None:
    app = _make_protected_app()
    captured: list[str | None] = []

    @app.middleware("http")
    async def capture_ip(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        if request.url.path == "/api/v1/healthz":
            captured.append(getattr(request.state, "client_ip", None))
        return response

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/healthz",
            headers={
                "X-Client-IP": "203.0.113.10",
                "X-Forwarded-For": "203.0.113.11",
                "X-Real-IP": "203.0.113.12",
                "Forwarded": "for=203.0.113.13",
            },
        )
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert captured == [None]


def test_post_healthz_requires_secret() -> None:
    app = _make_protected_app()
    with TestClient(app) as client:
        response = client.post("/api/v1/healthz")
    assert response.status_code == 403
    assert response.json() == {"error": "forbidden"}


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/healthz/",
        "/api/v1/healthz/extra",
        "/api/v1/readyz",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/",
        "/does-not-exist",
    ],
)
def test_all_non_healthz_routes_require_proxy_secret(path: str) -> None:
    app = _make_protected_app()
    with TestClient(app) as client:
        missing = client.get(path)
        wrong = client.get(path, headers={"X-Proxy-Secret": "wrong-secret"})
    for response in (missing, wrong):
        assert response.status_code == 403
        assert response.json() == {"error": "forbidden"}
        assert _PROXY_SECRET not in response.text


def test_readyz_allowed_with_valid_secret() -> None:
    app = _make_protected_app()
    with patch("app.main.check_db_ready", return_value=True), TestClient(app) as client:
        response = client.get(
            "/api/v1/readyz",
            headers={"X-Proxy-Secret": _PROXY_SECRET},
        )
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_valid_secret_populates_client_ip_only_from_x_client_ip() -> None:
    app = _make_protected_app()
    with TestClient(app) as client:
        with_client_ip = client.get(
            "/_test/client-ip",
            headers={
                "X-Proxy-Secret": _PROXY_SECRET,
                "X-Client-IP": "198.51.100.7",
                "X-Forwarded-For": "203.0.113.99",
                "X-Real-IP": "203.0.113.98",
                "Forwarded": "for=203.0.113.97",
            },
        )
        without_client_ip = client.get(
            "/_test/client-ip",
            headers={
                "X-Proxy-Secret": _PROXY_SECRET,
                "X-Forwarded-For": "203.0.113.99",
                "X-Real-IP": "203.0.113.98",
                "Forwarded": "for=203.0.113.97",
            },
        )
    assert with_client_ip.status_code == 200
    assert with_client_ip.json() == {"client_ip": "198.51.100.7"}
    assert without_client_ip.status_code == 200
    assert without_client_ip.json() == {"client_ip": None}


def test_missing_or_invalid_secret_never_populates_client_ip() -> None:
    app = _make_protected_app()
    captured: list[str | None] = []

    @app.middleware("http")
    async def capture_ip(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        captured.append(getattr(request.state, "client_ip", None))
        return response

    spoof_headers = {
        "X-Client-IP": "198.51.100.7",
        "X-Forwarded-For": "203.0.113.99",
        "X-Real-IP": "203.0.113.98",
        "Forwarded": "for=203.0.113.97",
    }
    with TestClient(app) as client:
        missing = client.get("/_test/client-ip", headers=spoof_headers)
        invalid = client.get(
            "/_test/client-ip",
            headers={**spoof_headers, "X-Proxy-Secret": "wrong-secret"},
        )
    assert missing.status_code == 403
    assert invalid.status_code == 403
    assert captured == [None, None]


def test_local_profile_without_secret_allows_direct_access_and_ignores_forwarded_ip() -> None:
    app = _make_protected_app(proxy_secret=None)
    with patch("app.main.check_db_ready", return_value=True), TestClient(app) as client:
        health = client.get("/api/v1/healthz")
        ready = client.get("/api/v1/readyz")
        docs = client.get("/docs")
        openapi = client.get("/openapi.json")
        ip_res = client.get(
            "/_test/client-ip",
            headers={
                "X-Client-IP": "198.51.100.7",
                "X-Forwarded-For": "203.0.113.99",
                "X-Real-IP": "203.0.113.98",
                "Forwarded": "for=203.0.113.97",
            },
        )
    assert health.status_code == 200
    assert ready.status_code == 200
    assert docs.status_code == 200
    assert openapi.status_code == 200
    assert ip_res.status_code == 200
    assert ip_res.json() == {"client_ip": None}


def test_padded_proxy_secret_is_normalized_and_enforced() -> None:
    app = _make_protected_app(proxy_secret="  padded-proxy-secret  ")
    with patch("app.main.check_db_ready", return_value=True), TestClient(app) as client:
        missing = client.get("/api/v1/readyz")
        wrong = client.get("/api/v1/readyz", headers={"X-Proxy-Secret": "wrong-secret"})
        valid = client.get("/api/v1/readyz", headers={"X-Proxy-Secret": "padded-proxy-secret"})
    assert missing.status_code == 403
    assert wrong.status_code == 403
    assert valid.status_code == 200
    assert valid.json() == {"status": "ready"}


def test_local_profile_with_configured_secret_enforces_proxy_auth() -> None:
    settings = Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="local",
        proxy_shared_secret="local-proxy-secret",  # type: ignore[arg-type]
    )
    fake_engine = MagicMock(spec=Engine)
    app = create_app(settings=settings, engine=fake_engine, startup_check=lambda _eng: None)
    with patch("app.main.check_db_ready", return_value=True), TestClient(app) as client:
        health = client.get("/api/v1/healthz")
        ready_missing = client.get("/api/v1/readyz")
        docs_wrong = client.get("/docs", headers={"X-Proxy-Secret": "wrong-secret"})
        ready_valid = client.get("/api/v1/readyz", headers={"X-Proxy-Secret": "local-proxy-secret"})
    assert health.status_code == 200
    assert ready_missing.status_code == 403
    assert ready_missing.json() == {"error": "forbidden"}
    assert docs_wrong.status_code == 403
    assert docs_wrong.json() == {"error": "forbidden"}
    assert ready_valid.status_code == 200
    assert ready_valid.json() == {"status": "ready"}
