import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine
from sqlalchemy.dialects import postgresql

from app.core.config import Settings
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE
from app.core.pagination import Cursor, decode_cursor, encode_cursor
from app.core.security import SESSION_COOKIE_NAME, generate_csrf_token, hash_token
from app.main import create_app
from app.modules.audit import repository, service
from app.modules.audit.repository import AuditEventRecord
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.identity.permissions import Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
    OrganizationRecord,
    UserMembershipRecord,
)
from app.modules.identity.service import ActiveOrgContext, AuthenticatedSession

_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"
_PROXY_SECRET = "test-proxy-shared-secret"
_SECRET_KEY = "test-signing-secret-key-at-least-32-chars"
_ORIGIN = "https://licentra-8w3.pages.dev"


def _make_settings() -> Settings:
    return Settings(
        database_url=_DB_URL,  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


def _fake_engine() -> tuple[MagicMock, MagicMock]:
    engine = MagicMock(spec=Engine)
    fake_conn = MagicMock(spec=Connection)
    fake_tx = MagicMock()
    fake_tx.is_active = True
    fake_conn.begin.return_value = fake_tx

    @contextmanager
    def _cm():  # type: ignore[no-untyped-def]
        yield fake_conn

    engine.begin.side_effect = _cm
    engine.connect.side_effect = _cm
    return engine, fake_conn


def _headers() -> dict[str, str]:
    return {"X-Proxy-Secret": _PROXY_SECRET, "X-Client-IP": "198.51.100.10"}


def _session_fixtures(
    *,
    role: Role,
    is_demo: bool = False,
) -> tuple[str, ActiveSessionRecord, OrganizationRecord, UserMembershipRecord, ActiveOrgContext]:
    raw_token = "t" * 43
    tok_hash = hash_token(raw_token)
    csrf = generate_csrf_token(_SECRET_KEY, tok_hash)
    user_id = uuid.uuid4()
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Acme",
        timezone="UTC",
        is_demo=is_demo,
        expires_at=datetime.now(UTC) + timedelta(hours=24) if is_demo else None,
    )
    sess = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        active_org_id=org.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        user_id=user_id,
        email="alice@example.com",
        display_name="Alice",
        is_active=True,
    )
    mem = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=org.is_demo,
        org_expires_at=org.expires_at,
        role=role.value,
        created_at=datetime.now(UTC),
    )
    auth_sess = AuthenticatedSession(
        session_id=sess.session_id,
        token_hash=sess.token_hash,
        user_id=sess.user_id,
        email=sess.email,
        display_name=sess.display_name,
        active_org_id=org.id,
        expires_at=sess.expires_at,
        csrf_token=csrf,
    )
    ctx = ActiveOrgContext(session=auth_sess, org=org, membership=mem, role=role)
    return raw_token, sess, org, mem, ctx


def test_resolve_request_id_accepts_safe_values_and_replaces_invalid() -> None:
    assert service.resolve_request_id("req-123_abc:456.789") == "req-123_abc:456.789"
    assert service.resolve_request_id("a" * 128) == "a" * 128

    for bad in (None, "", "   ", "a" * 129, "bad value", "bad\nheader", "bad/value", "<script>"):
        generated = service.resolve_request_id(bad)
        parsed = uuid.UUID(generated)
        assert parsed.version == 4


def test_record_event_uses_caller_connection_without_managing_transaction() -> None:
    conn = MagicMock(spec=Connection)
    org_id = uuid.uuid4()
    actor_id = uuid.uuid4()
    entity_id = uuid.uuid4()
    ts = datetime(2026, 12, 29, 11, 0, 0, tzinfo=UTC)

    event_id = service.record_event(
        conn,
        org_id=org_id,
        actor_id=actor_id,
        action=AuditAction.BRAND_CREATED,
        entity_type=AuditEntityType.BRAND,
        entity_id=entity_id,
        before=None,
        after={
            "id": entity_id,
            "name": "Acme",
            "created_at": ts,
            "action": AuditAction.BRAND_CREATED,
            "nested": (1, True, None),
        },
        request_id="req-ok-1",
    )

    assert isinstance(event_id, uuid.UUID)
    conn.execute.assert_called_once()
    conn.begin.assert_not_called()
    conn.commit.assert_not_called()
    conn.rollback.assert_not_called()
    conn.close.assert_not_called()

    stmt = conn.execute.call_args.args[0]
    params = stmt.compile(dialect=postgresql.dialect()).params  # type: ignore[no-untyped-call]
    assert params["id"] == event_id
    assert params["org_id"] == org_id
    assert params["actor_id"] == actor_id
    assert params["created_by"] == actor_id
    assert params["action"] == "brand.created"
    assert params["entity_type"] == "brand"
    assert params["entity_id"] == entity_id
    assert params["before"] is None
    assert params["after"] == {
        "id": str(entity_id),
        "name": "Acme",
        "created_at": ts.isoformat(),
        "action": "brand.created",
        "nested": [1, True, None],
    }
    assert params["request_id"] == "req-ok-1"


def test_record_event_sanitizes_invalid_request_id_and_allows_nullable_fields() -> None:
    conn = MagicMock(spec=Connection)
    service.record_event(
        conn,
        org_id=uuid.uuid4(),
        actor_id=None,
        action=AuditAction.CAMPAIGN_UPDATED,
        entity_type=AuditEntityType.CAMPAIGN,
        entity_id=uuid.uuid4(),
        request_id="invalid\nheader value" * 20,
    )
    stmt = conn.execute.call_args.args[0]
    params = stmt.compile(dialect=postgresql.dialect()).params  # type: ignore[no-untyped-call]
    assert params["actor_id"] is None
    assert params["created_by"] is None
    assert uuid.UUID(params["request_id"]).version == 4

    conn2 = MagicMock(spec=Connection)
    service.record_event(
        conn2,
        org_id=uuid.uuid4(),
        actor_id=None,
        action="custom.event",
        entity_type="brand",
        entity_id=uuid.uuid4(),
        request_id=None,
    )
    params2 = (
        conn2.execute.call_args.args[0]
        .compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
        .params
    )
    assert params2["request_id"] is None


def test_record_event_rejects_blank_metadata_and_unsafe_snapshot_objects() -> None:
    conn = MagicMock(spec=Connection)
    with pytest.raises(ValueError, match="non-blank"):
        service.record_event(
            conn,
            org_id=uuid.uuid4(),
            actor_id=None,
            action="   ",
            entity_type="brand",
            entity_id=uuid.uuid4(),
        )
    with pytest.raises(TypeError, match="Unsupported audit snapshot"):
        service.record_event(
            conn,
            org_id=uuid.uuid4(),
            actor_id=None,
            action="brand.created",
            entity_type="brand",
            entity_id=uuid.uuid4(),
            after={"bad": object()},
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        service.record_event(
            conn,
            org_id=uuid.uuid4(),
            actor_id=None,
            action="brand.created",
            entity_type="brand",
            entity_id=uuid.uuid4(),
            after={"ts": datetime(2026, 12, 29, 10, 0, 0)},
        )
    conn.execute.assert_not_called()


def test_repository_list_audit_events_filters_org_id_and_orders_desc() -> None:
    conn = MagicMock(spec=Connection)
    result = MagicMock()
    result.all.return_value = []
    conn.execute.return_value = result

    org_id = uuid.uuid4()
    entity_id = uuid.uuid4()
    ts = datetime(2026, 12, 29, 9, 0, 0, tzinfo=UTC)
    cursor = Cursor(created_at=ts, id=uuid.uuid4())

    repository.list_audit_events(
        conn,
        org_id=org_id,
        entity_type="brand",
        entity_id=entity_id,
        action="brand.created",
        cursor=cursor,
        limit=10,
    )

    stmt = conn.execute.call_args.args[0]
    compiled = stmt.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    sql = str(compiled)
    assert "audit_events.org_id =" in sql
    assert "audit_events.entity_type =" in sql
    assert "audit_events.entity_id =" in sql
    assert "audit_events.action =" in sql
    assert "(audit_events.created_at, audit_events.id) <" in sql
    assert "ORDER BY audit_events.created_at DESC, audit_events.id DESC" in sql
    assert "LIMIT" in sql
    assert org_id in compiled.params.values()
    assert 11 in compiled.params.values()


def test_audit_module_exposes_no_update_or_delete_operations() -> None:
    for mod in (repository, service):
        names = [n for n in dir(mod) if not n.startswith("_")]
        assert not any(
            verb in n.lower() for n in names for verb in ("update", "delete", "remove", "purge")
        )

    app = create_app(
        settings=_make_settings(),
        engine=_fake_engine()[0],
        startup_check=lambda _eng: None,
    )
    audit_paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/audit")
    }
    assert audit_paths == {"/api/v1/audit": ["get"]}


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        (Role.OWNER, 200),
        (Role.ADMIN, 200),
        (Role.RIGHTS_REVIEWER, 200),
        (Role.MANAGER, 403),
        (Role.VIEWER, 403),
    ],
)
def test_get_audit_enforces_view_audit_log_rbac_for_all_roles(
    role: Role,
    expected_status: int,
) -> None:
    engine, _conn = _fake_engine()
    raw_token, sess, org, mem, _ctx = _session_fixtures(role=role)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )
    event = AuditEventRecord(
        id=uuid.uuid4(),
        org_id=org.id,
        actor_id=sess.user_id,
        action="brand.created",
        entity_type="brand",
        entity_id=uuid.uuid4(),
        before=None,
        after={"name": "Acme"},
        request_id="req-1",
        created_at=datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC),
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.audit.repository.list_audit_events",
            return_value=[event],
        ) as mock_list,
    ):
        with TestClient(app, base_url=_ORIGIN) as client:
            client.cookies.set(SESSION_COOKIE_NAME, raw_token)
            resp = client.get("/api/v1/audit", headers=_headers())

    assert resp.status_code == expected_status
    if expected_status == 200:
        body = resp.json()
        assert len(body["items"]) == 1
        assert body["items"][0]["org_id"] == str(org.id)
        assert body["next_cursor"] is None
        assert mock_list.call_args.kwargs["org_id"] == org.id
    else:
        assert resp.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        assert resp.json()["code"] == "forbidden"
        mock_list.assert_not_called()


def test_get_audit_requires_auth_rejects_bad_cursor_and_paginates() -> None:
    engine, _conn = _fake_engine()
    raw_token, sess, org, mem, _ctx = _session_fixtures(role=Role.OWNER)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with TestClient(app, base_url=_ORIGIN) as client:
        unauth = client.get("/api/v1/audit", headers=_headers())
        assert unauth.status_code == 401
        assert unauth.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

        ts = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
        ev1 = AuditEventRecord(
            id=uuid.UUID("00000000-0000-0000-0000-000000000002"),
            org_id=org.id,
            actor_id=sess.user_id,
            action="brand.created",
            entity_type="brand",
            entity_id=uuid.uuid4(),
            before=None,
            after={"name": "A"},
            request_id="req-1",
            created_at=ts,
        )
        ev2 = AuditEventRecord(
            id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
            org_id=org.id,
            actor_id=sess.user_id,
            action="brand.updated",
            entity_type="brand",
            entity_id=ev1.entity_id,
            before={"name": "A"},
            after={"name": "B"},
            request_id="req-2",
            created_at=ts,
        )

        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        with (
            patch(
                "app.modules.identity.repository.get_active_session_by_token_hash",
                return_value=sess,
            ),
            patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
            patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
            patch(
                "app.modules.audit.repository.list_audit_events",
                return_value=[ev1, ev2],
            ) as mock_list,
        ):
            bad_cursor = client.get("/api/v1/audit?cursor=not-valid", headers=_headers())
            assert bad_cursor.status_code == 400
            assert bad_cursor.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
            assert bad_cursor.json()["code"] == "invalid_cursor"
            mock_list.assert_not_called()

            bad_limit = client.get("/api/v1/audit?limit=101", headers=_headers())
            assert bad_limit.status_code == 422
            assert bad_limit.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

            cursor_in = encode_cursor(ts + timedelta(seconds=1), uuid.uuid4())
            # Attempted client org_id query param is ignored; session org_id is always passed.
            other_org_id = uuid.uuid4()
            page_resp = client.get(
                f"/api/v1/audit?limit=1&cursor={cursor_in}&org_id={other_org_id}"
                f"&entity_type=brand&action=brand.created",
                headers=_headers(),
            )
            assert page_resp.status_code == 200
            data = page_resp.json()
            assert len(data["items"]) == 1
            assert data["items"][0]["id"] == str(ev1.id)
            assert data["next_cursor"] is not None
            assert decode_cursor(data["next_cursor"]) == Cursor(created_at=ts, id=ev1.id)
            assert mock_list.call_args.kwargs["org_id"] == org.id
            assert mock_list.call_args.kwargs["org_id"] != other_org_id
            assert mock_list.call_args.kwargs["limit"] == 1
            assert mock_list.call_args.kwargs["entity_type"] == "brand"
            assert mock_list.call_args.kwargs["action"] == "brand.created"
