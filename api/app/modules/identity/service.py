import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.errors import ProblemError
from app.core.limits import (
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
    LOGIN_RATE_LIMIT_WINDOW_SECONDS,
    consume_rate_limit,
)
from app.core.security import (
    dummy_verify_password,
    generate_csrf_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    needs_rehash,
    verify_csrf_token,
    verify_password,
)
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.identity import repository
from app.modules.identity.permissions import Action, Role, capabilities_for, is_permitted
from app.modules.identity.repository import OrganizationRecord, UserMembershipRecord
from app.modules.identity.schemas import (
    AuthSessionResponse,
    AuthUserResponse,
    InviteCreatedResponse,
    MemberResponse,
    MembershipSummaryResponse,
    OrgSummaryResponse,
)

# Bound concurrent Argon2id operations (64 MiB each) to protect Render Free 512 MB RAM.
_MAX_CONCURRENT_ARGON2 = 2
_ARGON2_ACQUIRE_TIMEOUT_SECONDS = 5.0
_argon2_semaphore = threading.BoundedSemaphore(value=_MAX_CONCURRENT_ARGON2)

INVITE_TTL_SECONDS = 7 * 24 * 3600


@dataclass(frozen=True, slots=True)
class AuthenticatedSession:
    session_id: uuid.UUID
    token_hash: str
    user_id: uuid.UUID
    email: str
    display_name: str
    active_org_id: uuid.UUID | None
    expires_at: datetime
    csrf_token: str
    active_org: OrgSummaryResponse | None = None
    active_role: Role | None = None
    capabilities: tuple[Action, ...] = ()
    memberships: tuple[MembershipSummaryResponse, ...] = ()

    def to_response(self) -> AuthSessionResponse:
        return AuthSessionResponse(
            user=AuthUserResponse(
                id=self.user_id,
                email=self.email,
                display_name=self.display_name,
            ),
            active_org_id=self.active_org_id,
            expires_at=self.expires_at,
            csrf_token=self.csrf_token,
            active_org=self.active_org,
            active_role=self.active_role,
            capabilities=list(self.capabilities),
            memberships=list(self.memberships),
        )


@dataclass(frozen=True, slots=True)
class IssuedSession:
    raw_session_token: str
    csrf_token: str
    max_age_seconds: int
    body: AuthSessionResponse


@dataclass(frozen=True, slots=True)
class ActiveOrgContext:
    session: AuthenticatedSession
    org: OrganizationRecord
    membership: UserMembershipRecord
    role: Role


def _require_secret_key(settings: Settings) -> str:
    if settings.secret_key is None:
        raise ProblemError(
            status_code=503,
            code="auth_not_configured",
            title="Authentication is not configured",
        )
    value = settings.secret_key.get_secret_value().strip()
    if not value:
        raise ProblemError(
            status_code=503,
            code="auth_not_configured",
            title="Authentication is not configured",
        )
    return value


def _run_with_argon2_slot[T](fn: Callable[[], T]) -> T:
    acquired = _argon2_semaphore.acquire(timeout=_ARGON2_ACQUIRE_TIMEOUT_SECONDS)
    if not acquired:
        raise ProblemError(
            status_code=503,
            code="service_busy",
            title="Authentication service is busy",
            detail="Please try again shortly.",
        )
    try:
        return fn()
    finally:
        _argon2_semaphore.release()


def _utc_now(now: datetime | None) -> datetime:
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None:
        raise ValueError("Timestamps must be timezone-aware.")
    return current.astimezone(UTC)


def _is_unique_violation(exc: IntegrityError, constraint_name: str) -> bool:
    orig = exc.orig
    if not isinstance(orig, UniqueViolation):
        return False
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) == constraint_name


def _is_email_unique_violation(exc: IntegrityError) -> bool:
    return _is_unique_violation(exc, "uq_users_email")


def _default_org_name(display_name: str) -> str:
    return f"{display_name}'s workspace"


def _parse_role(raw_role: str) -> Role:
    try:
        return Role(raw_role)
    except ValueError:
        raise ProblemError(
            status_code=403,
            code="forbidden",
            title="Access denied",
        ) from None


def _org_summary_from_membership(record: UserMembershipRecord) -> OrgSummaryResponse:
    return OrgSummaryResponse(
        id=record.org_id,
        name=record.org_name,
        timezone=record.org_timezone,
        is_demo=record.org_is_demo,
        expires_at=record.org_expires_at,
    )


def _build_session_context(
    memberships: list[UserMembershipRecord],
    active_org_id: uuid.UUID | None,
) -> tuple[
    uuid.UUID | None,
    OrgSummaryResponse | None,
    Role | None,
    tuple[Action, ...],
    tuple[MembershipSummaryResponse, ...],
]:
    summaries: list[MembershipSummaryResponse] = []
    active_org: OrgSummaryResponse | None = None
    active_role: Role | None = None
    caps: tuple[Action, ...] = ()

    for rec in memberships:
        try:
            role = Role(rec.role)
        except ValueError:
            continue
        org_summary = _org_summary_from_membership(rec)
        summaries.append(MembershipSummaryResponse(org=org_summary, role=role))
        if active_org_id is not None and rec.org_id == active_org_id:
            active_org = org_summary
            active_role = role
            caps = tuple(
                sorted(
                    capabilities_for(role, is_demo=rec.org_is_demo),
                    key=lambda action: action.value,
                )
            )

    if active_org is None:
        return None, None, None, (), tuple(summaries)
    return active_org_id, active_org, active_role, caps, tuple(summaries)


def _issue_session_record(
    *,
    settings: Settings,
    secret_key: str,
    now: datetime,
) -> tuple[uuid.UUID, str, str, int, datetime]:
    session_id = uuid.uuid4()
    raw_token = generate_opaque_token()
    token_hash = hash_token(raw_token)
    csrf_token = generate_csrf_token(secret_key, token_hash)
    max_age = settings.effective_session_ttl_seconds
    expires_at = now + timedelta(seconds=max_age)
    return session_id, raw_token, csrf_token, max_age, expires_at


def _require_org_permission(
    role: Role,
    action: Action,
    *,
    is_demo: bool,
    target_role: Role | str | None = None,
) -> None:
    if not is_permitted(role, action, is_demo=is_demo, target_role=target_role):
        raise ProblemError(
            status_code=403,
            code="forbidden",
            title="You do not have permission to perform this action",
        )


def _lock_org_and_authorize(
    conn: Connection,
    context: ActiveOrgContext,
    action: Action,
    *,
    target_role: Role | str | None = None,
) -> tuple[OrganizationRecord, Role]:
    org = repository.get_organization_for_update(conn, context.org.id)
    if org is None:
        raise ProblemError(
            status_code=404,
            code="organization_not_found",
            title="Organization not found",
        )
    actor = repository.get_user_membership_in_org(
        conn,
        user_id=context.session.user_id,
        org_id=org.id,
    )
    if actor is None:
        raise ProblemError(
            status_code=403,
            code="forbidden",
            title="You do not belong to the active organization",
        )
    actor_role = _parse_role(actor.role)
    _require_org_permission(
        actor_role,
        action,
        is_demo=org.is_demo,
        target_role=target_role,
    )
    return org, actor_role


def lock_org_and_authorize(
    conn: Connection,
    context: ActiveOrgContext,
    action: Action,
    *,
    target_role: Role | str | None = None,
) -> tuple[OrganizationRecord, Role]:
    """Lock the active organization row and re-verify the caller's live membership and role."""
    return _lock_org_and_authorize(conn, context, action, target_role=target_role)


def register_user(
    engine: Engine,
    settings: Settings,
    *,
    email: str,
    display_name: str,
    password: str,
    now: datetime | None = None,
) -> IssuedSession:
    if not settings.registration_enabled:
        raise ProblemError(
            status_code=403,
            code="registration_disabled",
            title="Registration is disabled",
        )

    secret_key = _require_secret_key(settings)
    current = _utc_now(now)
    # Hash outside any database transaction to avoid holding pooled connections idle.
    password_hash = _run_with_argon2_slot(lambda: hash_password(password))

    user_id = uuid.uuid4()
    org_id = uuid.uuid4()
    org_name = _default_org_name(display_name)
    membership_id = uuid.uuid4()
    session_id, raw_token, csrf_token, max_age, expires_at = _issue_session_record(
        settings=settings,
        secret_key=secret_key,
        now=current,
    )
    token_hash = hash_token(raw_token)

    try:
        with tenant_begin(engine, org_id=org_id, user_id=user_id) as conn:
            repository.create_user(
                conn,
                user_id=user_id,
                email=email,
                display_name=display_name,
                password_hash=password_hash,
            )
            repository.create_organization(
                conn,
                org_id=org_id,
                name=org_name,
                timezone="UTC",
                is_demo=False,
                expires_at=None,
                created_by=user_id,
            )
            repository.create_membership(
                conn,
                membership_id=membership_id,
                org_id=org_id,
                user_id=user_id,
                role=Role.OWNER,
                created_by=user_id,
            )
            repository.create_session(
                conn,
                session_id=session_id,
                user_id=user_id,
                token_hash=token_hash,
                expires_at=expires_at,
            )
            repository.update_session_active_org(
                conn,
                session_id=session_id,
                active_org_id=org_id,
            )
    except IntegrityError as exc:
        if _is_email_unique_violation(exc):
            raise ProblemError(
                status_code=409,
                code="email_already_exists",
                title="An account with this email already exists",
            ) from None
        raise ProblemError(
            status_code=500,
            code="internal_error",
            title="Account could not be created",
        ) from None

    org_summary = OrgSummaryResponse(
        id=org_id,
        name=org_name,
        timezone="UTC",
        is_demo=False,
        expires_at=None,
    )
    caps = sorted(capabilities_for(Role.OWNER, is_demo=False), key=lambda action: action.value)
    return IssuedSession(
        raw_session_token=raw_token,
        csrf_token=csrf_token,
        max_age_seconds=max_age,
        body=AuthSessionResponse(
            user=AuthUserResponse(id=user_id, email=email, display_name=display_name),
            active_org_id=org_id,
            expires_at=expires_at,
            csrf_token=csrf_token,
            active_org=org_summary,
            active_role=Role.OWNER,
            capabilities=caps,
            memberships=[MembershipSummaryResponse(org=org_summary, role=Role.OWNER)],
        ),
    )


def login_user(
    engine: Engine,
    settings: Settings,
    *,
    email: str,
    password: str,
    client_ip: str,
    now: datetime | None = None,
) -> IssuedSession:
    secret_key = _require_secret_key(settings)
    current = _utc_now(now)

    # Commit the rate-limit increment independently so failed logins still count.
    with engine.begin() as conn:
        limit_result = consume_rate_limit(
            conn,
            secret_key=secret_key,
            namespace="login",
            identifier=client_ip,
            limit=LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
            window_seconds=LOGIN_RATE_LIMIT_WINDOW_SECONDS,
            now=current,
        )

    if not limit_result.allowed:
        raise ProblemError(
            status_code=429,
            code="rate_limited",
            title="Too many login attempts",
            detail="Please try again later.",
            headers={"Retry-After": str(limit_result.retry_after_seconds)},
        )

    with engine.connect() as conn:
        user = repository.get_user_by_email(conn, email)

    # Run Argon2id outside DB transactions (with bounded concurrency) and equalize unknown users.
    if user is None or not user.is_active:
        _run_with_argon2_slot(lambda: dummy_verify_password(password))
        raise ProblemError(
            status_code=401,
            code="invalid_credentials",
            title="Invalid email or password",
        )

    stored_hash = user.password_hash
    password_ok = _run_with_argon2_slot(lambda: verify_password(stored_hash, password))
    if not password_ok:
        raise ProblemError(
            status_code=401,
            code="invalid_credentials",
            title="Invalid email or password",
        )

    new_hash: str | None = None
    if needs_rehash(stored_hash):
        new_hash = _run_with_argon2_slot(lambda: hash_password(password))

    session_id, raw_token, csrf_token, max_age, expires_at = _issue_session_record(
        settings=settings,
        secret_key=secret_key,
        now=current,
    )
    token_hash = hash_token(raw_token)

    with tenant_begin(engine, org_id=None, user_id=user.id) as conn:
        if new_hash is not None:
            repository.update_user_password_hash(
                conn,
                user_id=user.id,
                password_hash=new_hash,
                updated_at=current,
            )
        memberships = repository.list_user_memberships(conn, user.id)
        initial_org_id = memberships[0].org_id if memberships else None
        repository.create_session(
            conn,
            session_id=session_id,
            user_id=user.id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        if initial_org_id is not None:
            repository.update_session_active_org(
                conn,
                session_id=session_id,
                active_org_id=initial_org_id,
            )

    active_org_id, active_org, active_role, caps, membership_summaries = _build_session_context(
        memberships,
        initial_org_id,
    )
    return IssuedSession(
        raw_session_token=raw_token,
        csrf_token=csrf_token,
        max_age_seconds=max_age,
        body=AuthSessionResponse(
            user=AuthUserResponse(
                id=user.id,
                email=str(user.email),
                display_name=user.display_name,
            ),
            active_org_id=active_org_id,
            expires_at=expires_at,
            csrf_token=csrf_token,
            active_org=active_org,
            active_role=active_role,
            capabilities=list(caps),
            memberships=list(membership_summaries),
        ),
    )


def get_authenticated_session(
    engine: Engine,
    settings: Settings,
    raw_session_token: str | None,
    *,
    now: datetime | None = None,
) -> AuthenticatedSession:
    if not raw_session_token:
        raise ProblemError(
            status_code=401,
            code="unauthenticated",
            title="Authentication required",
        )

    secret_key = _require_secret_key(settings)
    current = _utc_now(now)
    token_hash = hash_token(raw_session_token)

    with engine.connect() as conn:
        record = repository.get_active_session_by_token_hash(
            conn,
            token_hash=token_hash,
            now=current,
        )

    if record is None or not record.is_active:
        raise ProblemError(
            status_code=401,
            code="unauthenticated",
            title="Authentication required",
        )

    with tenant_connect(engine, org_id=None, user_id=record.user_id) as conn:
        memberships = repository.list_user_memberships(conn, record.user_id)

    active_org_id, active_org, active_role, caps, membership_summaries = _build_session_context(
        memberships,
        record.active_org_id,
    )
    csrf_token = generate_csrf_token(secret_key, record.token_hash)
    return AuthenticatedSession(
        session_id=record.session_id,
        token_hash=record.token_hash,
        user_id=record.user_id,
        email=record.email,
        display_name=record.display_name,
        active_org_id=active_org_id,
        expires_at=record.expires_at,
        csrf_token=csrf_token,
        active_org=active_org,
        active_role=active_role,
        capabilities=caps,
        memberships=membership_summaries,
    )


def verify_session_csrf(
    settings: Settings,
    *,
    session_token_hash: str,
    cookie_token: str | None,
    header_token: str | None,
) -> None:
    secret_key = _require_secret_key(settings)
    if not verify_csrf_token(secret_key, session_token_hash, cookie_token, header_token):
        raise ProblemError(
            status_code=403,
            code="csrf_invalid",
            title="CSRF verification failed",
        )


def logout_session(
    engine: Engine,
    *,
    session_id: uuid.UUID,
    now: datetime | None = None,
) -> None:
    current = _utc_now(now)
    with engine.begin() as conn:
        repository.revoke_session(conn, session_id=session_id, revoked_at=current)


def resolve_active_org_context(
    engine: Engine,
    auth_session: AuthenticatedSession,
    action: Action | None = None,
    *,
    target_role: Role | str | None = None,
) -> ActiveOrgContext:
    if auth_session.active_org_id is None:
        raise ProblemError(
            status_code=403,
            code="org_context_required",
            title="No active organization selected",
        )

    with tenant_connect(engine, org_id=None, user_id=auth_session.user_id) as conn:
        membership = repository.get_user_membership_in_org(
            conn,
            user_id=auth_session.user_id,
            org_id=auth_session.active_org_id,
        )

    if membership is None:
        raise ProblemError(
            status_code=403,
            code="forbidden",
            title="You do not belong to the active organization",
        )

    role = _parse_role(membership.role)
    if action is not None:
        _require_org_permission(
            role,
            action,
            is_demo=membership.org_is_demo,
            target_role=target_role,
        )

    org = OrganizationRecord(
        id=membership.org_id,
        name=membership.org_name,
        timezone=membership.org_timezone,
        is_demo=membership.org_is_demo,
        expires_at=membership.org_expires_at,
    )
    return ActiveOrgContext(
        session=auth_session,
        org=org,
        membership=membership,
        role=role,
    )


def switch_active_org(
    engine: Engine,
    auth_session: AuthenticatedSession,
    *,
    org_id: uuid.UUID,
) -> AuthenticatedSession:
    with tenant_begin(engine, org_id=None, user_id=auth_session.user_id) as conn:
        target = repository.get_user_membership_in_org(
            conn,
            user_id=auth_session.user_id,
            org_id=org_id,
        )
        if target is None:
            raise ProblemError(
                status_code=404,
                code="organization_not_found",
                title="Organization not found",
            )
        repository.update_session_active_org(
            conn,
            session_id=auth_session.session_id,
            active_org_id=org_id,
        )
        memberships = repository.list_user_memberships(conn, auth_session.user_id)

    active_org_id, active_org, active_role, caps, membership_summaries = _build_session_context(
        memberships,
        org_id,
    )
    return AuthenticatedSession(
        session_id=auth_session.session_id,
        token_hash=auth_session.token_hash,
        user_id=auth_session.user_id,
        email=auth_session.email,
        display_name=auth_session.display_name,
        active_org_id=active_org_id,
        expires_at=auth_session.expires_at,
        csrf_token=auth_session.csrf_token,
        active_org=active_org,
        active_role=active_role,
        capabilities=caps,
        memberships=membership_summaries,
    )


def list_members(engine: Engine, context: ActiveOrgContext) -> list[MemberResponse]:
    with tenant_connect(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        rows = repository.list_org_members(conn, context.org.id)
    return [
        MemberResponse(
            id=row.id,
            user_id=row.user_id,
            email=row.email,
            display_name=row.display_name,
            role=_parse_role(row.role),
            created_at=row.created_at,
        )
        for row in rows
    ]


def add_member(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    email: str,
    role: Role,
) -> MemberResponse:
    _require_org_permission(
        context.role,
        Action.MANAGE_MEMBERS,
        is_demo=context.org.is_demo,
        target_role=role,
    )

    membership_id = uuid.uuid4()
    try:
        with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
            org, _actor_role = _lock_org_and_authorize(
                conn,
                context,
                Action.MANAGE_MEMBERS,
                target_role=role,
            )
            user = repository.get_user_by_email(conn, email)
            if user is None or not user.is_active:
                raise ProblemError(
                    status_code=404,
                    code="user_not_found",
                    title="User not found",
                )
            repository.create_membership(
                conn,
                membership_id=membership_id,
                org_id=org.id,
                user_id=user.id,
                role=role,
                created_by=context.session.user_id,
            )
            created = next(
                (m for m in repository.list_org_members(conn, org.id) if m.id == membership_id),
                None,
            )
    except IntegrityError as exc:
        if _is_unique_violation(exc, "uq_memberships_org_user"):
            raise ProblemError(
                status_code=409,
                code="already_a_member",
                title="User is already a member of this organization",
            ) from None
        raise ProblemError(
            status_code=500,
            code="internal_error",
            title="Member could not be added",
        ) from None

    if created is None:
        raise ProblemError(
            status_code=500,
            code="internal_error",
            title="Member could not be loaded",
        )
    return MemberResponse(
        id=created.id,
        user_id=created.user_id,
        email=created.email,
        display_name=created.display_name,
        role=_parse_role(created.role),
        created_at=created.created_at,
    )


def update_member_role(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    membership_id: uuid.UUID,
    new_role: Role,
) -> MemberResponse:
    _require_org_permission(
        context.role,
        Action.MANAGE_MEMBERS,
        is_demo=context.org.is_demo,
        target_role=new_role,
    )

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, actor_role = _lock_org_and_authorize(
            conn,
            context,
            Action.MANAGE_MEMBERS,
            target_role=new_role,
        )
        target = repository.get_membership_by_id_in_org(
            conn,
            membership_id=membership_id,
            org_id=org.id,
        )
        if target is None:
            raise ProblemError(
                status_code=404,
                code="membership_not_found",
                title="Membership not found",
            )
        current_target_role = _parse_role(target.role)
        _require_org_permission(
            actor_role,
            Action.MANAGE_MEMBERS,
            is_demo=org.is_demo,
            target_role=current_target_role,
        )
        if current_target_role is Role.OWNER and new_role is not Role.OWNER:
            if repository.count_org_owners(conn, org.id) <= 1:
                raise ProblemError(
                    status_code=409,
                    code="last_owner",
                    title="Cannot demote the last owner of the organization",
                )
        updated_count = repository.update_membership_role(
            conn,
            membership_id=membership_id,
            org_id=org.id,
            role=new_role,
        )
        if updated_count != 1:
            raise ProblemError(
                status_code=404,
                code="membership_not_found",
                title="Membership not found",
            )
        updated = next(
            (m for m in repository.list_org_members(conn, org.id) if m.id == membership_id),
            None,
        )

    if updated is None:
        raise ProblemError(
            status_code=500,
            code="internal_error",
            title="Member could not be loaded",
        )
    return MemberResponse(
        id=updated.id,
        user_id=updated.user_id,
        email=updated.email,
        display_name=updated.display_name,
        role=_parse_role(updated.role),
        created_at=updated.created_at,
    )


def create_invite(
    engine: Engine,
    context: ActiveOrgContext,
    *,
    role: Role,
    now: datetime | None = None,
) -> InviteCreatedResponse:
    _require_org_permission(
        context.role,
        Action.MANAGE_MEMBERS,
        is_demo=context.org.is_demo,
        target_role=role,
    )

    current = _utc_now(now)
    invite_id = uuid.uuid4()
    raw_token = generate_opaque_token()
    token_hash = hash_token(raw_token)
    expires_at = current + timedelta(seconds=INVITE_TTL_SECONDS)

    with tenant_begin(engine, org_id=context.org.id, user_id=context.session.user_id) as conn:
        org, _actor_role = _lock_org_and_authorize(
            conn,
            context,
            Action.MANAGE_MEMBERS,
            target_role=role,
        )
        repository.create_invite(
            conn,
            invite_id=invite_id,
            org_id=org.id,
            token_hash=token_hash,
            role=role,
            expires_at=expires_at,
            created_by=context.session.user_id,
        )

    return InviteCreatedResponse(
        id=invite_id,
        org_id=context.org.id,
        role=role,
        token=raw_token,
        expires_at=expires_at,
    )


def accept_invite(
    engine: Engine,
    auth_session: AuthenticatedSession,
    *,
    token: str,
    now: datetime | None = None,
) -> AuthenticatedSession:
    current = _utc_now(now)
    token_hash = hash_token(token)
    membership_id = uuid.uuid4()

    with engine.connect() as conn:
        invite_org_id = repository.lookup_invite_org_id_by_token_hash(
            conn,
            token_hash=token_hash,
        )
    if invite_org_id is None:
        raise ProblemError(
            status_code=404,
            code="invite_invalid",
            title="Invitation is invalid or expired",
        )

    try:
        with tenant_begin(engine, org_id=invite_org_id, user_id=auth_session.user_id) as conn:
            consumed = repository.consume_invite_atomically(
                conn,
                token_hash=token_hash,
                now=current,
            )
            if consumed is None:
                raise ProblemError(
                    status_code=404,
                    code="invite_invalid",
                    title="Invitation is invalid or expired",
                )
            org = repository.get_organization_for_update(conn, consumed.org_id)
            if org is None:
                raise ProblemError(
                    status_code=404,
                    code="invite_invalid",
                    title="Invitation is invalid or expired",
                )
            if org.is_demo:
                raise ProblemError(
                    status_code=403,
                    code="forbidden",
                    title="Invites are disabled for demo organizations",
                )
            existing = repository.get_user_membership_in_org(
                conn,
                user_id=auth_session.user_id,
                org_id=consumed.org_id,
            )
            if existing is not None:
                raise ProblemError(
                    status_code=409,
                    code="already_a_member",
                    title="User is already a member of this organization",
                )
            invite_role = _parse_role(consumed.role)
            repository.create_membership(
                conn,
                membership_id=membership_id,
                org_id=consumed.org_id,
                user_id=auth_session.user_id,
                role=invite_role,
                created_by=auth_session.user_id,
            )
            repository.update_session_active_org(
                conn,
                session_id=auth_session.session_id,
                active_org_id=consumed.org_id,
            )
            memberships = repository.list_user_memberships(conn, auth_session.user_id)
    except IntegrityError as exc:
        if _is_unique_violation(exc, "uq_memberships_org_user"):
            raise ProblemError(
                status_code=409,
                code="already_a_member",
                title="User is already a member of this organization",
            ) from None
        raise ProblemError(
            status_code=500,
            code="internal_error",
            title="Invitation could not be accepted",
        ) from None

    active_org_id, active_org, active_role, caps, membership_summaries = _build_session_context(
        memberships,
        consumed.org_id,
    )
    return AuthenticatedSession(
        session_id=auth_session.session_id,
        token_hash=auth_session.token_hash,
        user_id=auth_session.user_id,
        email=auth_session.email,
        display_name=auth_session.display_name,
        active_org_id=active_org_id,
        expires_at=auth_session.expires_at,
        csrf_token=auth_session.csrf_token,
        active_org=active_org,
        active_role=active_role,
        capabilities=caps,
        memberships=membership_summaries,
    )
