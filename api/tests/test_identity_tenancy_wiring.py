import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from sqlalchemy import Engine

from app.core.config import Settings
from app.core.errors import ProblemError
from app.core.limits import RateLimitResult
from app.core.security import generate_csrf_token, hash_password, hash_token
from app.modules.identity import service
from app.modules.identity.permissions import Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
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


class _FakeTx:
    def __init__(self, events: list[tuple[str, Any]]) -> None:
        self._events = events
        self.is_active = True

    def commit(self) -> None:
        self.is_active = False
        self._events.append(("commit", None))

    def rollback(self) -> None:
        self.is_active = False
        self._events.append(("rollback", None))


class _FakeConn:
    def __init__(self, events: list[tuple[str, Any]]) -> None:
        self._events = events

    def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> None:
        self._events.append(("exec", (str(stmt), params)))

    def begin(self) -> _FakeTx:
        tx = _FakeTx(self._events)
        self._events.append(("begin", None))
        return tx


class _RecordingEngine:
    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    @contextmanager
    def begin(self) -> Any:
        self.events.append(("engine.begin", None))
        conn = _FakeConn(self.events)
        tx = conn.begin()
        try:
            yield conn
        except BaseException:
            if tx.is_active:
                tx.rollback()
            raise
        else:
            if tx.is_active:
                tx.commit()
        finally:
            self.events.append(("close", None))

    @contextmanager
    def connect(self) -> Any:
        self.events.append(("engine.connect", None))
        try:
            yield _FakeConn(self.events)
        finally:
            self.events.append(("close", None))

    def set_config_calls(self) -> list[tuple[str, str]]:
        return [
            (sql, str(params["value"]))
            for kind, payload in self.events
            if kind == "exec"
            for sql, params in [payload]
            if "set_config(" in sql and params is not None
        ]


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


def _org(org_id: uuid.UUID | None = None, *, is_demo: bool = False) -> OrganizationRecord:
    return OrganizationRecord(
        id=org_id or uuid.uuid4(),
        name="Workspace",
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


def _session(user_id: uuid.UUID, active_org_id: uuid.UUID | None) -> AuthenticatedSession:
    tok_hash = hash_token("s" * 43)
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


def _context(role: Role = Role.OWNER) -> ActiveOrgContext:
    user_id = uuid.uuid4()
    org = _org()
    mem = _membership(user_id, org, role)
    return ActiveOrgContext(
        session=_session(user_id, org.id),
        org=org,
        membership=mem,
        role=role,
    )


def _assert_set_config_pair(
    events: list[tuple[str, Any]],
    *,
    org_value: str,
    user_value: str,
    start_idx: int = 0,
) -> int:
    for idx in range(start_idx, len(events) - 1):
        if events[idx][0] == "exec" and events[idx][1][0] == (
            "SELECT set_config('app.org_id', :value, true)"
        ):
            assert events[idx][1][1] == {"value": org_value}
            assert events[idx + 1] == (
                "exec",
                ("SELECT set_config('app.user_id', :value, true)", {"value": user_value}),
            )
            return idx
    raise AssertionError("Expected transaction-local set_config pair not found.")


def test_register_sets_org_and_user_context_before_tenant_inserts() -> None:
    rec = _RecordingEngine()
    calls: list[str] = []

    def _record(name: str):  # type: ignore[no-untyped-def]
        def _fn(*_args: object, **_kwargs: object) -> None:
            rec.events.append((f"repo:{name}", _kwargs))
            calls.append(name)

        return _fn

    with (
        patch("app.modules.identity.repository.create_user", side_effect=_record("create_user")),
        patch(
            "app.modules.identity.repository.create_organization",
            side_effect=_record("create_organization"),
        ),
        patch(
            "app.modules.identity.repository.create_membership",
            side_effect=_record("create_membership"),
        ),
        patch(
            "app.modules.identity.repository.create_session",
            side_effect=_record("create_session"),
        ),
        patch(
            "app.modules.identity.repository.update_session_active_org",
            side_effect=_record("update_session_active_org"),
        ),
    ):
        issued = service.register_user(
            cast(Engine, rec),
            _make_settings(),
            email="alice@example.com",
            display_name="Alice",
            password=_PW,
        )

    assert issued.body.active_org_id is not None
    idx_ctx = _assert_set_config_pair(
        rec.events,
        org_value=str(issued.body.active_org_id),
        user_value=str(issued.body.user.id),
    )
    repo_positions = [i for i, (kind, _) in enumerate(rec.events) if kind.startswith("repo:")]
    assert all(pos > idx_ctx + 1 for pos in repo_positions)
    assert calls == [
        "create_user",
        "create_organization",
        "create_membership",
        "create_session",
        "update_session_active_org",
    ]
    assert rec.events[-2:] == [("commit", None), ("close", None)]


def test_login_keeps_rate_limit_and_user_lookup_global_and_sets_user_context_for_memberships() -> (
    None
):
    rec = _RecordingEngine()
    user_id = uuid.uuid4()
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

    def _list_empty(_conn: object, _uid: uuid.UUID) -> list[UserMembershipRecord]:
        rec.events.append(("repo:list_memberships", None))
        return []

    with (
        patch("app.modules.identity.service.consume_rate_limit", return_value=rl),
        patch("app.modules.identity.repository.get_user_by_email", return_value=user),
        patch(
            "app.modules.identity.repository.list_user_memberships",
            side_effect=_list_empty,
        ),
        patch("app.modules.identity.repository.create_session"),
    ):
        issued = service.login_user(
            cast(Engine, rec),
            _make_settings(),
            email="alice@example.com",
            password=_PW,
            client_ip="198.51.100.1",
        )

    assert issued.body.active_org_id is None
    assert rec.set_config_calls() == [
        ("SELECT set_config('app.org_id', :value, true)", ""),
        ("SELECT set_config('app.user_id', :value, true)", str(user_id)),
    ]
    idx_ctx = _assert_set_config_pair(rec.events, org_value="", user_value=str(user_id))
    idx_list = next(i for i, (k, _) in enumerate(rec.events) if k == "repo:list_memberships")
    assert idx_list > idx_ctx + 1


def test_get_authenticated_session_splits_global_lookup_and_tenant_user_context() -> None:
    rec = _RecordingEngine()
    user_id = uuid.uuid4()
    org = _org()
    mem = _membership(user_id, org, Role.VIEWER)
    raw = "a" * 43
    active = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=hash_token(raw),
        active_org_id=org.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        user_id=user_id,
        email="alice@example.com",
        display_name="Alice",
        is_active=True,
    )

    def _get_sess(_c: object, **_kw: object) -> ActiveSessionRecord:
        rec.events.append(("repo:get_session", None))
        return active

    def _list_one(_c: object, _uid: uuid.UUID) -> list[UserMembershipRecord]:
        rec.events.append(("repo:list_memberships", None))
        return [mem]

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            side_effect=_get_sess,
        ),
        patch(
            "app.modules.identity.repository.list_user_memberships",
            side_effect=_list_one,
        ),
    ):
        sess = service.get_authenticated_session(cast(Engine, rec), _make_settings(), raw)

    assert sess.active_org_id == org.id
    idx_get = next(i for i, (k, _) in enumerate(rec.events) if k == "repo:get_session")
    idx_ctx = _assert_set_config_pair(rec.events, org_value="", user_value=str(user_id))
    idx_list = next(i for i, (k, _) in enumerate(rec.events) if k == "repo:list_memberships")
    assert idx_get < idx_ctx < idx_list
    assert rec.events[-2:] == [("rollback", None), ("close", None)]


def test_logout_remains_global_without_tenant_context() -> None:
    rec = _RecordingEngine()
    with patch("app.modules.identity.repository.revoke_session"):
        service.logout_session(cast(Engine, rec), session_id=uuid.uuid4())
    assert rec.set_config_calls() == []


def test_resolve_active_org_and_switch_org_never_trust_client_org_id_as_context() -> None:
    rec_resolve = _RecordingEngine()
    user_id = uuid.uuid4()
    org1 = _org()
    org2 = _org()
    sess = _session(user_id, org1.id)
    m1 = _membership(user_id, org1, Role.OWNER)
    m2 = _membership(user_id, org2, Role.VIEWER)

    with patch(
        "app.modules.identity.repository.get_user_membership_in_org",
        return_value=m1,
    ):
        ctx = service.resolve_active_org_context(cast(Engine, rec_resolve), sess)
    assert ctx.org.id == org1.id
    _assert_set_config_pair(rec_resolve.events, org_value="", user_value=str(user_id))
    assert rec_resolve.events[-2:] == [("rollback", None), ("close", None)]

    rec_switch = _RecordingEngine()
    with (
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=m2),
        patch("app.modules.identity.repository.update_session_active_org"),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[m1, m2]),
    ):
        switched = service.switch_active_org(cast(Engine, rec_switch), sess, org_id=org2.id)
    assert switched.active_org_id == org2.id
    # Requested org2.id must NOT be passed into app.org_id.
    assert rec_switch.set_config_calls() == [
        ("SELECT set_config('app.org_id', :value, true)", ""),
        ("SELECT set_config('app.user_id', :value, true)", str(user_id)),
    ]


def test_member_and_invite_operations_set_both_org_and_user_context() -> None:
    ctx = _context(Role.OWNER)
    member_id = uuid.uuid4()
    target_user = UserRecord(
        id=uuid.uuid4(),
        email="bob@example.com",
        display_name="Bob",
        password_hash="$argon2id$hash",
        is_active=True,
    )
    detail = MemberDetailRecord(
        id=member_id,
        user_id=target_user.id,
        email="bob@example.com",
        display_name="Bob",
        role=Role.VIEWER.value,
        created_at=datetime.now(UTC),
    )
    target_mem = MembershipRecord(
        id=member_id,
        org_id=ctx.org.id,
        user_id=target_user.id,
        role=Role.VIEWER.value,
        created_at=datetime.now(UTC),
    )

    rec_list = _RecordingEngine()
    with patch("app.modules.identity.repository.list_org_members", return_value=[detail]):
        service.list_members(cast(Engine, rec_list), ctx)
    _assert_set_config_pair(
        rec_list.events,
        org_value=str(ctx.org.id),
        user_value=str(ctx.session.user_id),
    )
    assert rec_list.events[-2:] == [("rollback", None), ("close", None)]

    rec_add = _RecordingEngine()
    created_ids: list[uuid.UUID] = []

    def _capture_mem(_conn: object, **kwargs: object) -> None:
        created_ids.append(cast(uuid.UUID, kwargs["membership_id"]))

    def _list_created(_conn: object, _org_id: uuid.UUID) -> list[MemberDetailRecord]:
        mid = created_ids[0]
        return [
            MemberDetailRecord(
                id=mid,
                user_id=target_user.id,
                email="bob@example.com",
                display_name="Bob",
                role=Role.ADMIN.value,
                created_at=datetime.now(UTC),
            )
        ]

    with (
        patch("app.modules.identity.repository.get_organization_for_update", return_value=ctx.org),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=ctx.membership,
        ),
        patch("app.modules.identity.repository.get_user_by_email", return_value=target_user),
        patch("app.modules.identity.repository.create_membership", side_effect=_capture_mem),
        patch("app.modules.identity.repository.list_org_members", side_effect=_list_created),
    ):
        added = service.add_member(
            cast(Engine, rec_add), ctx, email="bob@example.com", role=Role.ADMIN
        )
    assert added.role is Role.ADMIN
    _assert_set_config_pair(
        rec_add.events,
        org_value=str(ctx.org.id),
        user_value=str(ctx.session.user_id),
    )
    assert rec_add.events[-2:] == [("commit", None), ("close", None)]

    rec_upd = _RecordingEngine()
    with (
        patch("app.modules.identity.repository.get_organization_for_update", return_value=ctx.org),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=ctx.membership,
        ),
        patch(
            "app.modules.identity.repository.get_membership_by_id_in_org", return_value=target_mem
        ),
        patch("app.modules.identity.repository.update_membership_role", return_value=1),
        patch("app.modules.identity.repository.list_org_members", return_value=[detail]),
    ):
        service.update_member_role(
            cast(Engine, rec_upd), ctx, membership_id=member_id, new_role=Role.MANAGER
        )
    _assert_set_config_pair(
        rec_upd.events,
        org_value=str(ctx.org.id),
        user_value=str(ctx.session.user_id),
    )
    assert rec_upd.events[-2:] == [("commit", None), ("close", None)]

    rec_inv = _RecordingEngine()
    with (
        patch("app.modules.identity.repository.get_organization_for_update", return_value=ctx.org),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=ctx.membership,
        ),
        patch("app.modules.identity.repository.create_invite"),
    ):
        service.create_invite(cast(Engine, rec_inv), ctx, role=Role.MANAGER)
    _assert_set_config_pair(
        rec_inv.events,
        org_value=str(ctx.org.id),
        user_value=str(ctx.session.user_id),
    )
    assert rec_inv.events[-2:] == [("commit", None), ("close", None)]


def test_accept_invite_looks_up_first_then_runs_atomic_tenant_tx_and_rolls_back_on_error() -> None:
    user_id = uuid.uuid4()
    org = _org()
    sess = _session(user_id, None)
    consumed = ConsumedInviteRecord(id=uuid.uuid4(), org_id=org.id, role="manager")
    mem = _membership(user_id, org, Role.MANAGER)

    # Happy path: global SECURITY DEFINER lookup -> tenant_begin(org, user) -> commit.
    rec = _RecordingEngine()

    def _lookup(_c: object, **_kw: object) -> uuid.UUID:
        rec.events.append(("repo:lookup", None))
        return org.id

    def _consume(_c: object, **_kw: object) -> ConsumedInviteRecord:
        rec.events.append(("repo:consume", None))
        return consumed

    def _create_mem(_c: object, **_kw: object) -> None:
        rec.events.append(("repo:create_membership", None))

    def _upd_sess(_c: object, **_kw: object) -> None:
        rec.events.append(("repo:update_session", None))

    def _list_mem(_c: object, _uid: uuid.UUID) -> list[UserMembershipRecord]:
        rec.events.append(("repo:list_memberships", None))
        return [mem]

    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            side_effect=_lookup,
        ),
        patch(
            "app.modules.identity.repository.consume_invite_atomically",
            side_effect=_consume,
        ),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=org),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=None),
        patch(
            "app.modules.identity.repository.create_membership",
            side_effect=_create_mem,
        ),
        patch(
            "app.modules.identity.repository.update_session_active_org",
            side_effect=_upd_sess,
        ),
        patch(
            "app.modules.identity.repository.list_user_memberships",
            side_effect=_list_mem,
        ),
    ):
        updated = service.accept_invite(cast(Engine, rec), sess, token="t" * 32)

    assert updated.active_org_id == org.id
    idx_lookup = next(i for i, (k, _) in enumerate(rec.events) if k == "repo:lookup")
    idx_ctx = _assert_set_config_pair(rec.events, org_value=str(org.id), user_value=str(user_id))
    idx_consume = next(i for i, (k, _) in enumerate(rec.events) if k == "repo:consume")
    idx_create = next(i for i, (k, _) in enumerate(rec.events) if k == "repo:create_membership")
    idx_upd_sess = next(i for i, (k, _) in enumerate(rec.events) if k == "repo:update_session")
    idx_list = next(i for i, (k, _) in enumerate(rec.events) if k == "repo:list_memberships")
    assert idx_lookup < idx_ctx < idx_consume < idx_create < idx_upd_sess < idx_list
    assert rec.events[-2:] == [("commit", None), ("close", None)]

    # Race / duplicate member inside Step 2 rolls back the atomic transaction.
    rec_race = _RecordingEngine()
    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            return_value=org.id,
        ),
        patch("app.modules.identity.repository.consume_invite_atomically", return_value=None),
        pytest.raises(ProblemError) as exc_race,
    ):
        service.accept_invite(cast(Engine, rec_race), sess, token="t" * 32)
    assert exc_race.value.status_code == 404
    assert exc_race.value.code == "invite_invalid"
    assert rec_race.events[-2:] == [("rollback", None), ("close", None)]

    rec_dup = _RecordingEngine()
    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            return_value=org.id,
        ),
        patch("app.modules.identity.repository.consume_invite_atomically", return_value=consumed),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=org),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        pytest.raises(ProblemError) as exc_dup,
    ):
        service.accept_invite(cast(Engine, rec_dup), sess, token="t" * 32)
    assert exc_dup.value.status_code == 409
    assert exc_dup.value.code == "already_a_member"
    assert rec_dup.events[-2:] == [("rollback", None), ("close", None)]


def test_service_module_has_no_session_level_set_or_contextvars() -> None:
    source = Path(service.__file__).read_text(encoding="utf-8")
    assert "contextvars" not in source
    assert "SET app." not in source
    assert "set_config(" not in source


def test_register_partial_failure_rolls_back_tenant_transaction() -> None:
    rec = _RecordingEngine()
    with (
        patch("app.modules.identity.repository.create_user"),
        patch("app.modules.identity.repository.create_organization"),
        patch(
            "app.modules.identity.repository.create_membership",
            side_effect=RuntimeError("membership write failed"),
        ),
        pytest.raises(RuntimeError, match="membership write failed"),
    ):
        service.register_user(
            cast(Engine, rec),
            _make_settings(),
            email="alice@example.com",
            display_name="Alice",
            password=_PW,
        )
    assert len(rec.set_config_calls()) == 2
    assert rec.events[-2:] == [("rollback", None), ("close", None)]


def test_accept_invite_demo_org_403_rolls_back_tenant_transaction() -> None:
    rec = _RecordingEngine()
    user_id = uuid.uuid4()
    demo_org = _org(is_demo=True)
    sess = _session(user_id, None)
    consumed = ConsumedInviteRecord(id=uuid.uuid4(), org_id=demo_org.id, role="viewer")
    with (
        patch(
            "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
            return_value=demo_org.id,
        ),
        patch("app.modules.identity.repository.consume_invite_atomically", return_value=consumed),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=demo_org),
        pytest.raises(ProblemError) as exc_demo,
    ):
        service.accept_invite(cast(Engine, rec), sess, token="t" * 32)
    assert exc_demo.value.status_code == 403
    assert exc_demo.value.code == "forbidden"
    _assert_set_config_pair(rec.events, org_value=str(demo_org.id), user_value=str(user_id))
    assert rec.events[-2:] == [("rollback", None), ("close", None)]


def test_get_authenticated_session_missing_or_inactive_never_sets_tenant_context() -> None:
    for record in (
        None,
        ActiveSessionRecord(
            session_id=uuid.uuid4(),
            token_hash=hash_token("x" * 43),
            active_org_id=None,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            user_id=uuid.uuid4(),
            email="inactive@example.com",
            display_name="Inactive",
            is_active=False,
        ),
    ):
        rec = _RecordingEngine()
        with (
            patch(
                "app.modules.identity.repository.get_active_session_by_token_hash",
                return_value=record,
            ),
            patch("app.modules.identity.repository.list_user_memberships") as mock_list,
            pytest.raises(ProblemError) as exc_info,
        ):
            service.get_authenticated_session(cast(Engine, rec), _make_settings(), "x" * 43)
        assert exc_info.value.status_code == 401
        assert exc_info.value.code == "unauthenticated"
        assert rec.set_config_calls() == []
        assert mock_list.call_count == 0
