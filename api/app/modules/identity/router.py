import uuid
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
    get_active_org_context,
    get_client_ip,
    get_engine,
    get_runtime_settings,
    require_allowed_origin,
    require_auth,
    require_csrf_auth,
    require_csrf_org_permission,
)
from app.modules.identity.permissions import Action
from app.modules.identity.schemas import (
    AcceptInviteRequest,
    AddMemberRequest,
    AuthSessionResponse,
    CreateInviteRequest,
    InviteCreatedResponse,
    LoginRequest,
    MemberResponse,
    RegisterRequest,
    SwitchOrgRequest,
    UpdateMemberRoleRequest,
)
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
members_router = APIRouter(prefix="/api/v1/members", tags=["members"])
invites_router = APIRouter(prefix="/api/v1/invites", tags=["invites"])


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


@router.post("/switch-org", status_code=200, response_model=AuthSessionResponse)
def switch_org(
    payload: SwitchOrgRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    auth_session: Annotated[AuthenticatedSession, Depends(require_csrf_auth)],
) -> AuthSessionResponse:
    updated = service.switch_active_org(engine, auth_session, org_id=payload.org_id)
    return updated.to_response()


@members_router.get("", status_code=200, response_model=list[MemberResponse])
def list_members(
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[ActiveOrgContext, Depends(get_active_org_context)],
) -> list[MemberResponse]:
    return service.list_members(engine, context)


@members_router.post("", status_code=201, response_model=MemberResponse)
def add_member(
    payload: AddMemberRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.MANAGE_MEMBERS)),
    ],
) -> MemberResponse:
    return service.add_member(engine, context, email=payload.email, role=payload.role)


@members_router.patch("/{membership_id}", status_code=200, response_model=MemberResponse)
def update_member_role(
    membership_id: uuid.UUID,
    payload: UpdateMemberRoleRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.MANAGE_MEMBERS)),
    ],
) -> MemberResponse:
    return service.update_member_role(
        engine,
        context,
        membership_id=membership_id,
        new_role=payload.role,
    )


@invites_router.post("", status_code=201, response_model=InviteCreatedResponse)
def create_invite(
    payload: CreateInviteRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    context: Annotated[
        ActiveOrgContext,
        Depends(require_csrf_org_permission(Action.MANAGE_MEMBERS)),
    ],
) -> InviteCreatedResponse:
    return service.create_invite(engine, context, role=payload.role)


@invites_router.post("/accept", status_code=200, response_model=AuthSessionResponse)
def accept_invite(
    payload: AcceptInviteRequest,
    engine: Annotated[Engine, Depends(get_engine)],
    auth_session: Annotated[AuthenticatedSession, Depends(require_csrf_auth)],
) -> AuthSessionResponse:
    updated = service.accept_invite(engine, auth_session, token=payload.token)
    return updated.to_response()
