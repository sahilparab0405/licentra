from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy import Engine

from app.core.config import Settings
from app.core.security import (
    clear_csrf_cookie,
    clear_session_cookie,
    cookies_must_be_secure,
    set_csrf_cookie,
    set_session_cookie,
)
from app.modules.identity import service
from app.modules.identity.dependencies import (
    get_client_ip,
    get_engine,
    get_runtime_settings,
    require_allowed_origin,
    require_auth,
    require_csrf_auth,
)
from app.modules.identity.schemas import AuthSessionResponse, LoginRequest, RegisterRequest
from app.modules.identity.service import AuthenticatedSession

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post("/register", status_code=201, response_model=AuthSessionResponse)
def register(
    payload: RegisterRequest,
    response: Response,
    engine: Annotated[Engine, Depends(get_engine)],
    settings: Annotated[Settings, Depends(get_runtime_settings)],
    _origin_ok: Annotated[None, Depends(require_allowed_origin)],
) -> AuthSessionResponse:
    issued = service.register_user(
        engine,
        settings,
        email=payload.email,
        display_name=payload.display_name,
        password=payload.password,
    )
    secure = cookies_must_be_secure(settings.deployment_profile)
    set_session_cookie(
        response,
        issued.raw_session_token,
        max_age=issued.max_age_seconds,
        secure=secure,
    )
    set_csrf_cookie(
        response,
        issued.csrf_token,
        max_age=issued.max_age_seconds,
        secure=secure,
    )
    return issued.body


@router.post("/login", status_code=200, response_model=AuthSessionResponse)
def login(
    payload: LoginRequest,
    response: Response,
    engine: Annotated[Engine, Depends(get_engine)],
    settings: Annotated[Settings, Depends(get_runtime_settings)],
    client_ip: Annotated[str, Depends(get_client_ip)],
    _origin_ok: Annotated[None, Depends(require_allowed_origin)],
) -> AuthSessionResponse:
    issued = service.login_user(
        engine,
        settings,
        email=payload.email,
        password=payload.password,
        client_ip=client_ip,
    )
    secure = cookies_must_be_secure(settings.deployment_profile)
    set_session_cookie(
        response,
        issued.raw_session_token,
        max_age=issued.max_age_seconds,
        secure=secure,
    )
    set_csrf_cookie(
        response,
        issued.csrf_token,
        max_age=issued.max_age_seconds,
        secure=secure,
    )
    return issued.body


@router.post("/logout", status_code=204)
def logout(
    engine: Annotated[Engine, Depends(get_engine)],
    settings: Annotated[Settings, Depends(get_runtime_settings)],
    auth_session: Annotated[AuthenticatedSession, Depends(require_csrf_auth)],
) -> Response:
    service.logout_session(engine, session_id=auth_session.session_id)
    response = Response(status_code=204)
    secure = cookies_must_be_secure(settings.deployment_profile)
    clear_session_cookie(response, secure=secure)
    clear_csrf_cookie(response, secure=secure)
    return response


@router.get("/me", status_code=200, response_model=AuthSessionResponse)
def me(
    auth_session: Annotated[AuthenticatedSession, Depends(require_auth)],
) -> AuthSessionResponse:
    return auth_session.to_response()
