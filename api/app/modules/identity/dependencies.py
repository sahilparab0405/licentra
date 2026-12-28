from collections.abc import Callable

from fastapi import Request
from sqlalchemy import Engine

from app.core.config import Settings
from app.core.errors import ProblemError
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    is_origin_allowed,
)
from app.modules.identity import service
from app.modules.identity.permissions import Action
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession


def get_runtime_settings(request: Request) -> Settings:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is None:
        raise ProblemError(
            status_code=503,
            code="auth_not_configured",
            title="Application configuration unavailable",
        )
    return settings


def get_engine(request: Request) -> Engine:
    engine: Engine | None = getattr(request.app.state, "engine", None)
    if engine is None:
        raise ProblemError(
            status_code=503,
            code="database_unavailable",
            title="Database unavailable",
        )
    return engine


def get_client_ip(request: Request) -> str:
    proxy_secret: str | None = getattr(request.app.state, "proxy_shared_secret", None)
    if proxy_secret is not None:
        trusted_ip: str | None = getattr(request.state, "client_ip", None)
        return trusted_ip or "unknown"
    if request.client is not None and request.client.host:
        return request.client.host
    return "unknown"


def require_allowed_origin(request: Request) -> None:
    settings = get_runtime_settings(request)
    if not is_origin_allowed(request.headers.get("origin"), settings.app_origin):
        raise ProblemError(
            status_code=403,
            code="origin_not_allowed",
            title="Request origin is not allowed",
        )


def require_auth(request: Request) -> AuthenticatedSession:
    settings = get_runtime_settings(request)
    engine = get_engine(request)
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    return service.get_authenticated_session(engine, settings, raw_token)


def require_csrf_auth(request: Request) -> AuthenticatedSession:
    require_allowed_origin(request)
    settings = get_runtime_settings(request)
    auth_session = require_auth(request)
    service.verify_session_csrf(
        settings,
        session_token_hash=auth_session.token_hash,
        cookie_token=request.cookies.get(CSRF_COOKIE_NAME),
        header_token=request.headers.get(CSRF_HEADER_NAME),
    )
    return auth_session


def get_active_org_context(request: Request) -> ActiveOrgContext:
    engine = get_engine(request)
    auth_session = require_auth(request)
    return service.resolve_active_org_context(engine, auth_session)


def require_org_permission(action: Action) -> Callable[[Request], ActiveOrgContext]:
    def _dependency(request: Request) -> ActiveOrgContext:
        engine = get_engine(request)
        auth_session = require_auth(request)
        return service.resolve_active_org_context(engine, auth_session, action)

    return _dependency


def require_csrf_org_permission(action: Action) -> Callable[[Request], ActiveOrgContext]:
    def _dependency(request: Request) -> ActiveOrgContext:
        engine = get_engine(request)
        auth_session = require_csrf_auth(request)
        return service.resolve_active_org_context(engine, auth_session, action)

    return _dependency
