import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from psycopg.errors import Diagnostic, UniqueViolation
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request

from app.core.config import Settings
from app.core.errors import ProblemError
from app.core.limits import RateLimitResult
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    hash_password,
    hash_token,
)
from app.modules.identity import dependencies, service
from app.modules.identity.permissions import Action, Role
from app.modules.identity.repository import (
    ConsumedInviteRecord,
    MemberDetailRecord,
    MembershipRecord,
    OrganizationRecord,
    UserMembershipRecord,
    UserRecord,
)
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"


def _make_settings() -> Settings:
    return Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret="test-proxy-secret",  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


def _fake_engine() -> MagicMock:
    engine = MagicMock(spec=Engine)
    fake_conn = MagicMock()

    @contextmanager
    def _cm():  # type: ignore[no-untyped-def]
        yield fake_conn

    engine.begin.side_effect = _cm
    engine.connect.side_effect = _cm
    return engine


def _org(
    org_id: uuid.UUID | None = None,
    *,
    name: str = "Acme",
    is_demo: bool = False,
) -> OrganizationRecord:
    return OrganizationRecord(
        id=org_id or uuid.uuid4(),
        name=name,
        timezone="UTC",
        is_demo=is_demo,
        expires_at=datetime.now(UTC) + timedelta(hours=24) if is_demo else None,
    )


def _membership(
    user_id: uuid.UUID,
    org: OrganizationRecord,
    role: Role,
) -> UserMembershipRecord:
    return UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=org.is_demo,
        org_expires_at=org.expires_at,
        role=role.value,
        created_at=datetime.now(UTC),
    )


def _session(
    user_id: uuid.UUID,
    active_org_id: uuid.UUID | None,
) -> AuthenticatedSession:
    raw = "s" * 43
    tok_hash = hash_token(raw)
    return AuthenticatedSession(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        user_id=user_id,
        email="alice@example.com",
        display_name="Alice",
        active_org_id=active_org_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        csrf_token=generate_csrf_token(_SECRET_KEY, tok_hash),
    )


def _context(role: Role, *, is_demo: bool = False) -> ActiveOrgContext:
    user_id = uuid.uuid4()
    org = _org(is_demo=is_demo)
    mem = _membership(user_id, org, role)
    return ActiveOrgContext(
        session=_session(user_id, org.id),
        org=org,
        membership=mem,
        role=role,
    )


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
            return self._fake_diag  # type: ignore[return-value]

    return _FakeUniqueViolation(constraint_name)


def _make_request(
    engine: Engine,
    settings: Settings,
    *,
    origin: str | None = _ORIGIN,
    session_token: str | None = None,
    csrf_cookie: str | None = None,
    csrf_header: str | None = None,
) -> Request:
    raw_headers: list[tuple[bytes, bytes]] = []
    if origin is not None:
        raw_headers.append((b"origin", origin.encode("latin-1")))
    cookie_parts: list[str] = []
    if session_token is not None:
        cookie_parts.append(f"{SESSION_COOKIE_NAME}={session_token}")
    if csrf_cookie is not None:
        cookie_parts.append(f"{CSRF_COOKIE_NAME}={csrf_cookie}")
    if cookie_parts:
        raw_headers.append((b"cookie", "; ".join(cookie_parts).encode("latin-1")))
    if csrf_header is not None:
        raw_headers.append((CSRF_HEADER_NAME.lower().encode("latin-1"), csrf_header.encode()))

    app_state = type("State", (), {"engine": engine, "settings": settings})()
    app = type("App", (), {"state": app_state})()
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/members",
        "headers": raw_headers,
        "app": app,
    }
    return Request(scope)


def test_login_selects_earliest_membership_deterministically() -> None:
    engine = _fake_engine()
    user_id = uuid.uuid4()
    org1 = _org(name="First Org")
    org2 = _org(name="Second Org")
    m1 = _membership(user_id, org1, Role.OWNER)
    m2 = _membership(user_id, org2, Role.VIEWER)
    user = UserRecord(
        id=user_id,
        email="alice@example.com",
        display_name="Alice",
        password_hash=hash_password(_PW),
        is_active=True,
    )
    rl = RateLimitResult(
        allowed=True, count=1, limit=10, window_start=datetime.now(UTC), retry_after_seconds=900
    )
    with (
        patch("app.modules.identity.service.consume_rate_limit", return_value=rl),
        patch("app.modules.identity.repository.get_user_by_email", return_value=user),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[m1, m2]),
        patch("app.modules.identity.repository.create_session"),
        patch("app.modules.identity.repository.update_session_active_org") as mock_set_org,
    ):
        issued = service.login_user(
            engine,
            _make_settings(),
            email="alice@example.com",
            password=_PW,
            client_ip="198.51.100.1",
        )

    assert issued.body.active_org_id == org1.id
    assert issued.body.active_role is Role.OWNER
    assert len(issued.body.memberships) == 2
    assert Action.MANAGE_MEMBERS in issued.body.capabilities
    assert mock_set_org.call_args.kwargs["active_org_id"] == org1.id


def test_switch_org_verifies_membership_and_hides_non_member_org() -> None:
    engine = _fake_engine()
    user_id = uuid.uuid4()
    org1 = _org(name="Org 1")
    org2 = _org(name="Org 2")
    sess = _session(user_id, org1.id)
    m1 = _membership(user_id, org1, Role.OWNER)
    m2 = _membership(user_id, org2, Role.VIEWER)

    with (
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=None),
        pytest.raises(ProblemError) as exc_info,
    ):
        service.switch_active_org(engine, sess, org_id=org2.id)
    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "organization_not_found"

    with (
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=m2),
        patch("app.modules.identity.repository.update_session_active_org") as mock_update,
        patch("app.modules.identity.repository.list_user_memberships", return_value=[m1, m2]),
    ):
        switched = service.switch_active_org(engine, sess, org_id=org2.id)

    assert mock_update.call_args.kwargs["active_org_id"] == org2.id
    assert switched.active_org_id == org2.id
    assert switched.active_role is Role.VIEWER
    assert list(switched.capabilities) == [Action.RUN_CHECKS]


def test_add_member_enforces_admin_owner_demo_and_duplicate_rules() -> None:
    engine = _fake_engine()
    admin_ctx = _context(Role.ADMIN)
    demo_ctx = _context(Role.OWNER, is_demo=True)

    with pytest.raises(ProblemError) as exc_owner:
        service.add_member(engine, admin_ctx, email="new@example.com", role=Role.OWNER)
    assert exc_owner.value.status_code == 403

    with pytest.raises(ProblemError) as exc_demo:
        service.add_member(engine, demo_ctx, email="new@example.com", role=Role.VIEWER)
    assert exc_demo.value.status_code == 403

    existing_user = UserRecord(
        id=uuid.uuid4(),
        email="new@example.com",
        display_name="New",
        password_hash="$argon2id$hash",
        is_active=True,
    )
    orig = _make_unique_violation("uq_memberships_org_user")
    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=admin_ctx.org,
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=admin_ctx.membership,
        ),
        patch("app.modules.identity.repository.get_user_by_email", return_value=existing_user),
        patch(
            "app.modules.identity.repository.create_membership",
            side_effect=IntegrityError("insert", {}, orig),
        ),
        pytest.raises(ProblemError) as exc_dup,
    ):
        service.add_member(engine, admin_ctx, email="new@example.com", role=Role.MANAGER)
    assert exc_dup.value.status_code == 409
    assert exc_dup.value.code == "already_a_member"


def test_update_member_role_last_owner_cross_org_and_admin_owner_guards() -> None:
    engine = _fake_engine()
    owner_ctx = _context(Role.OWNER)
    admin_ctx = _context(Role.ADMIN)
    target_id = uuid.uuid4()
    owner_member = MembershipRecord(
        id=target_id,
        org_id=owner_ctx.org.id,
        user_id=owner_ctx.session.user_id,
        role=Role.OWNER.value,
        created_at=datetime.now(UTC),
    )

    # Last owner cannot be demoted (locks parent org first).
    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=owner_ctx.org,
        ) as mock_lock,
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=owner_ctx.membership,
        ),
        patch(
            "app.modules.identity.repository.get_membership_by_id_in_org",
            return_value=owner_member,
        ),
        patch("app.modules.identity.repository.count_org_owners", return_value=1),
        pytest.raises(ProblemError) as exc_last,
    ):
        service.update_member_role(engine, owner_ctx, membership_id=target_id, new_role=Role.ADMIN)
    assert mock_lock.call_count == 1
    assert exc_last.value.status_code == 409
    assert exc_last.value.code == "last_owner"

    # Cross-org membership returns 404.
    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=owner_ctx.org,
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=owner_ctx.membership,
        ),
        patch("app.modules.identity.repository.get_membership_by_id_in_org", return_value=None),
        pytest.raises(ProblemError) as exc_404,
    ):
        service.update_member_role(
            engine, owner_ctx, membership_id=uuid.uuid4(), new_role=Role.VIEWER
        )
    assert exc_404.value.status_code == 404
    assert exc_404.value.code == "membership_not_found"

    # Admin cannot demote an existing owner.
    admin_target = MembershipRecord(
        id=target_id,
        org_id=admin_ctx.org.id,
        user_id=uuid.uuid4(),
        role=Role.OWNER.value,
        created_at=datetime.now(UTC),
    )
    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=admin_ctx.org,
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=admin_ctx.membership,
        ),
        patch(
            "app.modules.identity.repository.get_membership_by_id_in_org",
            return_value=admin_target,
        ),
        pytest.raises(ProblemError) as exc_adm,
    ):
        service.update_member_role(engine, admin_ctx, membership_id=target_id, new_role=Role.VIEWER)
    assert exc_adm.value.status_code == 403

    # Owner can demote when >= 2 owners exist.
    updated_detail = MemberDetailRecord(
        id=target_id,
        user_id=owner_member.user_id,
        email="alice@example.com",
        display_name="Alice",
        role=Role.ADMIN.value,
        created_at=owner_member.created_at,
    )
    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=owner_ctx.org,
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=owner_ctx.membership,
        ),
        patch(
            "app.modules.identity.repository.get_membership_by_id_in_org",
            return_value=owner_member,
        ),
        patch("app.modules.identity.repository.count_org_owners", return_value=2),
        patch("app.modules.identity.repository.update_membership_role", return_value=1),
        patch("app.modules.identity.repository.list_org_members", return_value=[updated_detail]),
    ):
        res = service.update_member_role(
            engine, owner_ctx, membership_id=target_id, new_role=Role.ADMIN
        )
    assert res.role is Role.ADMIN


def test_create_and_accept_invite_hashing_expiry_demo_and_duplicate() -> None:
    engine = _fake_engine()
    owner_ctx = _context(Role.OWNER)
    demo_ctx = _context(Role.OWNER, is_demo=True)
    fixed_now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)

    with pytest.raises(ProblemError) as exc_demo:
        service.create_invite(engine, demo_ctx, role=Role.VIEWER, now=fixed_now)
    assert exc_demo.value.status_code == 403

    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=owner_ctx.org,
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=owner_ctx.membership,
        ),
        patch("app.modules.identity.repository.create_invite") as mock_create,
    ):
        created = service.create_invite(engine, owner_ctx, role=Role.MANAGER, now=fixed_now)
    assert created.expires_at == fixed_now + timedelta(days=7)
    stored_hash = mock_create.call_args.kwargs["token_hash"]
    assert stored_hash == hash_token(created.token)
    assert stored_hash != created.token

    # Invalid / expired / already-used invite returns 404 invite_invalid.
    user_id = uuid.uuid4()
    sess = _session(user_id, None)
    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            return_value=None,
        ),
        patch("app.modules.identity.repository.consume_invite_atomically") as mock_consume_none,
        pytest.raises(ProblemError) as exc_inv,
    ):
        service.accept_invite(engine, sess, token=created.token, now=fixed_now)
    assert exc_inv.value.status_code == 404
    assert exc_inv.value.code == "invite_invalid"
    assert mock_consume_none.call_count == 0

    # Demo org invite acceptance raises 403 (transaction rolls back used_at).
    demo_org = _org(is_demo=True)
    consumed_demo = ConsumedInviteRecord(id=uuid.uuid4(), org_id=demo_org.id, role="viewer")
    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            return_value=demo_org.id,
        ),
        patch(
            "app.modules.identity.repository.consume_invite_atomically",
            return_value=consumed_demo,
        ),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=demo_org),
        pytest.raises(ProblemError) as exc_demo_acc,
    ):
        service.accept_invite(engine, sess, token=created.token, now=fixed_now)
    assert exc_demo_acc.value.status_code == 403

    # Existing member gets 409 already_a_member (transaction rolls back used_at).
    target_org = _org()
    existing_mem = _membership(user_id, target_org, Role.VIEWER)
    consumed_ok = ConsumedInviteRecord(id=uuid.uuid4(), org_id=target_org.id, role="manager")
    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            return_value=target_org.id,
        ),
        patch(
            "app.modules.identity.repository.consume_invite_atomically",
            return_value=consumed_ok,
        ),
        patch(
            "app.modules.identity.repository.get_organization_for_update", return_value=target_org
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=existing_mem,
        ),
        pytest.raises(ProblemError) as exc_dup,
    ):
        service.accept_invite(engine, sess, token=created.token, now=fixed_now)
    assert exc_dup.value.status_code == 409
    assert exc_dup.value.code == "already_a_member"


def test_org_permission_dependencies_fail_closed_and_enforce_csrf() -> None:
    engine = _fake_engine()
    settings = _make_settings()
    user_id = uuid.uuid4()
    org = _org()
    sess = _session(user_id, None)
    req = _make_request(engine, settings)

    # No active org fails closed with 403 org_context_required.
    with (
        patch("app.modules.identity.service.get_authenticated_session", return_value=sess),
        pytest.raises(ProblemError) as exc_no_org,
    ):
        dependencies.get_active_org_context(req)
    assert exc_no_org.value.status_code == 403
    assert exc_no_org.value.code == "org_context_required"

    # Viewer denied MANAGE_MEMBERS; allowed RUN_CHECKS.
    active_sess = _session(user_id, org.id)
    viewer_mem = _membership(user_id, org, Role.VIEWER)
    with (
        patch("app.modules.identity.service.get_authenticated_session", return_value=active_sess),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org", return_value=viewer_mem
        ),
    ):
        with pytest.raises(ProblemError) as exc_denied:
            dependencies.require_org_permission(Action.MANAGE_MEMBERS)(req)
        assert exc_denied.value.status_code == 403
        ctx = dependencies.require_org_permission(Action.RUN_CHECKS)(req)
        assert ctx.role is Role.VIEWER

    # CSRF-protected org dependency enforces Origin + CSRF before permission check.
    bad_req = _make_request(engine, settings, origin="https://evil.example")
    with pytest.raises(ProblemError) as exc_origin:
        dependencies.require_csrf_org_permission(Action.MANAGE_MEMBERS)(bad_req)
    assert exc_origin.value.status_code == 403
    assert exc_origin.value.code == "origin_not_allowed"

    raw_session = "r" * 43
    tok_hash = hash_token(raw_session)
    csrf_tok = generate_csrf_token(_SECRET_KEY, tok_hash)
    owner_sess = AuthenticatedSession(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        user_id=user_id,
        email="alice@example.com",
        display_name="Alice",
        active_org_id=org.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        csrf_token=csrf_tok,
    )
    owner_mem = _membership(user_id, org, Role.OWNER)
    ok_req = _make_request(
        engine,
        settings,
        session_token=raw_session,
        csrf_cookie=csrf_tok,
        csrf_header=csrf_tok,
    )
    with (
        patch("app.modules.identity.service.get_authenticated_session", return_value=owner_sess),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=owner_mem),
    ):
        ctx = dependencies.require_csrf_org_permission(Action.MANAGE_MEMBERS)(ok_req)
    assert ctx.org.id == org.id
    assert ctx.role is Role.OWNER


def test_admin_cannot_promote_to_owner_or_invite_owner() -> None:
    engine = _fake_engine()
    admin_ctx = _context(Role.ADMIN)

    with pytest.raises(ProblemError) as exc_promote:
        service.update_member_role(
            engine,
            admin_ctx,
            membership_id=uuid.uuid4(),
            new_role=Role.OWNER,
        )
    assert exc_promote.value.status_code == 403
    assert exc_promote.value.code == "forbidden"

    with pytest.raises(ProblemError) as exc_invite:
        service.create_invite(engine, admin_ctx, role=Role.OWNER)
    assert exc_invite.value.status_code == 403
    assert exc_invite.value.code == "forbidden"


def test_demo_org_rejects_member_role_update() -> None:
    engine = _fake_engine()
    demo_ctx = _context(Role.OWNER, is_demo=True)

    with pytest.raises(ProblemError) as exc_demo:
        service.update_member_role(
            engine,
            demo_ctx,
            membership_id=uuid.uuid4(),
            new_role=Role.VIEWER,
        )
    assert exc_demo.value.status_code == 403
    assert exc_demo.value.code == "forbidden"


@pytest.mark.parametrize("user_case", ["missing", "inactive"])
def test_add_member_unknown_or_inactive_email_returns_404(user_case: str) -> None:
    engine = _fake_engine()
    owner_ctx = _context(Role.OWNER)
    target_user = (
        None
        if user_case == "missing"
        else UserRecord(
            id=uuid.uuid4(),
            email="inactive@example.com",
            display_name="Inactive",
            password_hash="$argon2id$hash",
            is_active=False,
        )
    )
    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=owner_ctx.org,
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=owner_ctx.membership,
        ),
        patch("app.modules.identity.repository.get_user_by_email", return_value=target_user),
        patch("app.modules.identity.repository.create_membership") as mock_create,
        pytest.raises(ProblemError) as exc_info,
    ):
        service.add_member(engine, owner_ctx, email="inactive@example.com", role=Role.VIEWER)
    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "user_not_found"
    assert mock_create.call_count == 0


def test_failed_invite_acceptance_does_not_create_membership_or_switch_org() -> None:
    engine = _fake_engine()
    user_id = uuid.uuid4()
    sess = _session(user_id, None)
    fixed_now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)

    demo_org = _org(is_demo=True)
    consumed_demo = ConsumedInviteRecord(id=uuid.uuid4(), org_id=demo_org.id, role="viewer")
    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            return_value=demo_org.id,
        ),
        patch(
            "app.modules.identity.repository.consume_invite_atomically",
            return_value=consumed_demo,
        ),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=demo_org),
        patch("app.modules.identity.repository.create_membership") as mock_create,
        patch("app.modules.identity.repository.update_session_active_org") as mock_switch,
        pytest.raises(ProblemError) as exc_demo,
    ):
        service.accept_invite(engine, sess, token="t" * 32, now=fixed_now)
    assert exc_demo.value.status_code == 403
    assert mock_create.call_count == 0
    assert mock_switch.call_count == 0

    real_org = _org()
    existing = _membership(user_id, real_org, Role.VIEWER)
    consumed_ok = ConsumedInviteRecord(id=uuid.uuid4(), org_id=real_org.id, role="manager")
    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            return_value=real_org.id,
        ),
        patch(
            "app.modules.identity.repository.consume_invite_atomically",
            return_value=consumed_ok,
        ),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=real_org),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=existing,
        ),
        patch("app.modules.identity.repository.create_membership") as mock_create_dup,
        patch("app.modules.identity.repository.update_session_active_org") as mock_switch_dup,
        pytest.raises(ProblemError) as exc_dup,
    ):
        service.accept_invite(engine, sess, token="t" * 32, now=fixed_now)
    assert exc_dup.value.status_code == 409
    assert exc_dup.value.code == "already_a_member"
    assert mock_create_dup.call_count == 0
    assert mock_switch_dup.call_count == 0


@pytest.mark.parametrize("csrf_case", ["missing", "mismatched"])
def test_require_csrf_org_permission_rejects_missing_or_mismatched_csrf(csrf_case: str) -> None:
    engine = _fake_engine()
    settings = _make_settings()
    user_id = uuid.uuid4()
    org = _org()
    raw_session = "r" * 43
    tok_hash = hash_token(raw_session)
    csrf_tok = generate_csrf_token(_SECRET_KEY, tok_hash)
    owner_sess = AuthenticatedSession(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        user_id=user_id,
        email="alice@example.com",
        display_name="Alice",
        active_org_id=org.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        csrf_token=csrf_tok,
    )
    req = _make_request(
        engine,
        settings,
        session_token=raw_session,
        csrf_cookie=csrf_tok,
        csrf_header=None if csrf_case == "missing" else "wrong-csrf-token",
    )
    with (
        patch("app.modules.identity.service.get_authenticated_session", return_value=owner_sess),
        patch("app.modules.identity.repository.get_user_membership_in_org") as mock_mem,
        pytest.raises(ProblemError) as exc_info,
    ):
        dependencies.require_csrf_org_permission(Action.MANAGE_MEMBERS)(req)
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "csrf_invalid"
    assert mock_mem.call_count == 0


def test_list_members_scopes_query_to_active_org() -> None:
    engine = _fake_engine()
    ctx = _context(Role.VIEWER)
    row = MemberDetailRecord(
        id=uuid.uuid4(),
        user_id=ctx.session.user_id,
        email="alice@example.com",
        display_name="Alice",
        role=Role.VIEWER.value,
        created_at=datetime.now(UTC),
    )
    with patch("app.modules.identity.repository.list_org_members", return_value=[row]) as mock_list:
        members = service.list_members(engine, ctx)

    assert mock_list.call_count == 1
    assert mock_list.call_args.args[1] == ctx.org.id
    assert len(members) == 1
    assert members[0].role is Role.VIEWER


@pytest.mark.parametrize("fresh_state", ["demoted_to_viewer", "removed"])
@pytest.mark.parametrize("operation", ["add_member", "update_member_role", "create_invite"])
def test_stale_admin_context_reverified_after_org_lock(
    fresh_state: str,
    operation: str,
) -> None:
    engine = _fake_engine()
    stale_admin_ctx = _context(Role.ADMIN)
    refreshed_actor = (
        None
        if fresh_state == "removed"
        else _membership(stale_admin_ctx.session.user_id, stale_admin_ctx.org, Role.VIEWER)
    )
    with (
        patch(
            "app.modules.identity.repository.get_organization_for_update",
            return_value=stale_admin_ctx.org,
        ) as mock_lock,
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=refreshed_actor,
        ) as mock_reread,
        patch("app.modules.identity.repository.create_membership") as mock_create_mem,
        patch("app.modules.identity.repository.update_membership_role") as mock_update_role,
        patch("app.modules.identity.repository.create_invite") as mock_create_inv,
        pytest.raises(ProblemError) as exc_info,
    ):
        if operation == "add_member":
            service.add_member(engine, stale_admin_ctx, email="new@example.com", role=Role.VIEWER)
        elif operation == "update_member_role":
            service.update_member_role(
                engine,
                stale_admin_ctx,
                membership_id=uuid.uuid4(),
                new_role=Role.VIEWER,
            )
        else:
            service.create_invite(engine, stale_admin_ctx, role=Role.VIEWER)

    assert mock_lock.call_count == 1
    assert mock_reread.call_count == 1
    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "forbidden"
    assert mock_create_mem.call_count == 0
    assert mock_update_role.call_count == 0
    assert mock_create_inv.call_count == 0
