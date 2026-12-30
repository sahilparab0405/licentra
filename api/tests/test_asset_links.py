import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine
from sqlalchemy.dialects import postgresql

from app.core.config import Settings
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE, ProblemError
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    hash_token,
)
from app.main import create_app
from app.modules.agreements import service as agreements_service
from app.modules.agreements.repository import AgreementRecord
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import repository, service
from app.modules.catalog.repository import AssetAgreementRecord, AssetRecord
from app.modules.identity.permissions import Action, Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
    OrganizationRecord,
    UserMembershipRecord,
)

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
    conn = MagicMock(spec=Connection)
    tx = MagicMock()
    tx.is_active = True
    conn.begin.return_value = tx

    @contextmanager
    def _cm():  # type: ignore[no-untyped-def]
        yield conn

    engine.begin.side_effect = _cm
    engine.connect.side_effect = _cm
    return engine, conn


def _headers(
    *,
    origin: str | None = _ORIGIN,
    csrf: str | None = None,
    req_id: str | None = None,
) -> dict[str, str]:
    headers = {"X-Proxy-Secret": _PROXY_SECRET, "X-Client-IP": "198.51.100.10"}
    if origin is not None:
        headers["Origin"] = origin
    if csrf is not None:
        headers[CSRF_HEADER_NAME] = csrf
    if req_id is not None:
        headers["X-Request-ID"] = req_id
    return headers


def _session_fixtures(
    *,
    role: Role = Role.OWNER,
) -> tuple[str, str, ActiveSessionRecord, OrganizationRecord, UserMembershipRecord]:
    raw_token = "t" * 43
    tok_hash = hash_token(raw_token)
    csrf = generate_csrf_token(_SECRET_KEY, tok_hash)
    now = datetime.now(UTC)
    org = OrganizationRecord(
        id=uuid.uuid4(),
        name="Acme",
        timezone="UTC",
        is_demo=False,
        expires_at=None,
    )
    sess = ActiveSessionRecord(
        session_id=uuid.uuid4(),
        token_hash=tok_hash,
        active_org_id=org.id,
        expires_at=now + timedelta(hours=1),
        user_id=uuid.uuid4(),
        email="owner@example.com",
        display_name="Owner",
        is_active=True,
    )
    mem = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=False,
        org_expires_at=None,
        role=role.value,
        created_at=now,
    )
    return raw_token, csrf, sess, org, mem


def _asset_rec(org_id: uuid.UUID) -> AssetRecord:
    now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    return AssetRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        campaign_id=uuid.uuid4(),
        creator_id=uuid.uuid4(),
        type="video",
        title="Hero Reel",
        external_url="https://cdn.example.com/hero.mp4",
        storage_key=None,
        sha256=None,
        delivered_on=date(2027, 2, 1),
        first_published_on=date(2027, 3, 1),
        created_at=now,
        updated_at=now,
        created_by=uuid.uuid4(),
    )


def _agreement_rec(org_id: uuid.UUID) -> AgreementRecord:
    now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    return AgreementRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        brand_id=uuid.uuid4(),
        creator_id=uuid.uuid4(),
        campaign_id=None,
        title="Master Talent Agreement",
        signed_on=date(2027, 1, 15),
        timezone="UTC",
        status="active",
        created_at=now,
        updated_at=now,
        created_by=uuid.uuid4(),
    )


def _link_rec(
    org_id: uuid.UUID,
    asset_id: uuid.UUID,
    agreement_id: uuid.UUID,
) -> AssetAgreementRecord:
    now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    return AssetAgreementRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        asset_id=asset_id,
        agreement_id=agreement_id,
        created_at=now,
        created_by=uuid.uuid4(),
    )


def _compile_sql(stmt: Any) -> tuple[str, dict[str, Any]]:
    compiled = stmt.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    return str(compiled), dict(compiled.params)


def test_only_approved_asset_agreement_routes_registered() -> None:
    app = create_app(
        settings=_make_settings(),
        engine=_fake_engine()[0],
        startup_check=lambda _eng: None,
    )
    paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/assets")
    }
    assert paths == {
        "/api/v1/assets": ["get", "post"],
        "/api/v1/assets/{asset_id}": ["get", "patch"],
        "/api/v1/assets/{asset_id}/agreements/{agreement_id}": ["delete", "put"],
    }


def test_ensure_agreement_exists_checks_org_and_raises_404() -> None:
    conn = MagicMock(spec=Connection)
    org_id = uuid.uuid4()
    agreement = _agreement_rec(org_id)

    with patch(
        "app.modules.agreements.repository.get_agreement_by_id",
        side_effect=[agreement, None],
    ) as mock_get:
        agreements_service.ensure_agreement_exists(conn, org_id=org_id, agreement_id=agreement.id)
        assert mock_get.call_args.kwargs == {"org_id": org_id, "agreement_id": agreement.id}

        with pytest.raises(ProblemError) as exc_info:
            agreements_service.ensure_agreement_exists(
                conn, org_id=org_id, agreement_id=uuid.uuid4()
            )
    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "agreement_not_found"


def test_asset_agreement_repository_conflict_and_org_scoping() -> None:
    conn = MagicMock(spec=Connection)
    result = MagicMock()
    result.one_or_none.return_value = None
    conn.execute.return_value = result

    org_id = uuid.uuid4()
    asset_id = uuid.uuid4()
    agreement_id = uuid.uuid4()

    repository.insert_asset_agreement_if_absent(
        conn,
        link_id=uuid.uuid4(),
        org_id=org_id,
        asset_id=asset_id,
        agreement_id=agreement_id,
        created_by=uuid.uuid4(),
    )
    ins_sql, ins_params = _compile_sql(conn.execute.call_args.args[0])
    assert "ON CONFLICT ON CONSTRAINT uq_asset_agreements_org_asset_agreement DO NOTHING" in ins_sql
    assert "RETURNING" in ins_sql
    assert org_id in ins_params.values()

    repository.get_asset_agreement_link(
        conn, org_id=org_id, asset_id=asset_id, agreement_id=agreement_id
    )
    get_sql, get_params = _compile_sql(conn.execute.call_args.args[0])
    assert "asset_agreements.org_id =" in get_sql
    assert "asset_agreements.asset_id =" in get_sql
    assert "asset_agreements.agreement_id =" in get_sql
    assert org_id in get_params.values()

    repository.delete_asset_agreement_link(
        conn, org_id=org_id, asset_id=asset_id, agreement_id=agreement_id
    )
    del_sql, del_params = _compile_sql(conn.execute.call_args.args[0])
    assert "DELETE FROM asset_agreements" in del_sql
    assert "asset_agreements.org_id =" in del_sql
    assert "asset_agreements.asset_id =" in del_sql
    assert "asset_agreements.agreement_id =" in del_sql
    assert "RETURNING" in del_sql
    assert org_id in del_params.values()

    repo_deletes = [
        n
        for n in dir(repository)
        if not n.startswith("_")
        and callable(getattr(repository, n))
        and getattr(getattr(repository, n), "__module__", None) == repository.__name__
        and any(v in n.lower() for v in ("delete", "remove", "purge"))
    ]
    assert repo_deletes == ["delete_asset_agreement_link", "delete_campaign_creator_link"]
    svc_deletes = [
        n
        for n in dir(service)
        if not n.startswith("_")
        and callable(getattr(service, n))
        and getattr(getattr(service, n), "__module__", None) == service.__name__
        and any(v in n.lower() for v in ("delete", "remove", "purge"))
    ]
    assert svc_deletes == []


def test_put_asset_agreement_creates_201_with_audit_and_is_idempotent_200() -> None:
    engine, conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.MANAGER)
    asset = _asset_rec(org.id)
    agreement = _agreement_rec(org.id)
    link = _link_rec(org.id, asset.id, agreement.id)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org, Role.MANAGER),
        ) as mock_auth,
        patch("app.modules.catalog.repository.get_asset_by_id", return_value=asset),
        patch(
            "app.modules.agreements.service.ensure_agreement_exists",
            return_value=None,
        ) as mock_ensure_agr,
        patch(
            "app.modules.catalog.repository.insert_asset_agreement_if_absent",
            side_effect=[link, None],
        ),
        patch("app.modules.catalog.repository.get_asset_agreement_link", return_value=link),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        first = client.put(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}?org_id={uuid.uuid4()}",
            headers=_headers(csrf=csrf, req_id="req-aa-1"),
        )
        assert first.status_code == 201
        assert first.json()["id"] == str(link.id)
        assert first.json()["org_id"] == str(org.id)
        assert first.json()["asset_id"] == str(asset.id)
        assert first.json()["agreement_id"] == str(agreement.id)
        assert mock_auth.call_args.args[0] is conn
        assert mock_auth.call_args.args[2] == Action.EDIT_CATALOG_AND_ASSETS
        assert mock_ensure_agr.call_args.args == (conn,)
        assert mock_ensure_agr.call_args.kwargs == {
            "org_id": org.id,
            "agreement_id": agreement.id,
        }
        # Confirm the final write transaction applied org + user transaction-local context.
        set_config_calls = [
            (str(c.args[0]), c.args[1]) for c in conn.execute.call_args_list if len(c.args) >= 2
        ]
        assert len(set_config_calls) >= 2
        assert set_config_calls[-2:] == [
            ("SELECT set_config('app.org_id', :value, true)", {"value": str(org.id)}),
            ("SELECT set_config('app.user_id', :value, true)", {"value": str(sess.user_id)}),
        ]
        mock_audit.assert_called_once()
        assert mock_audit.call_args.args == (conn,)
        assert mock_audit.call_args.kwargs["action"] == AuditAction.ASSET_AGREEMENT_LINKED
        assert mock_audit.call_args.kwargs["entity_type"] == AuditEntityType.ASSET_AGREEMENT
        assert mock_audit.call_args.kwargs["entity_id"] == link.id
        assert mock_audit.call_args.kwargs["before"] is None
        assert mock_audit.call_args.kwargs["after"] == {
            "id": link.id,
            "asset_id": asset.id,
            "agreement_id": agreement.id,
        }
        assert mock_audit.call_args.kwargs["request_id"] == "req-aa-1"

        mock_audit.reset_mock()
        second = client.put(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf=csrf, req_id="bad\nheader"),
        )
        assert second.status_code == 200
        assert second.json()["id"] == str(link.id)
        mock_audit.assert_not_called()


def test_put_asset_agreement_concurrent_delete_race_returns_409_without_audit() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.ADMIN)
    asset = _asset_rec(org.id)
    agreement = _agreement_rec(org.id)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org, Role.ADMIN),
        ),
        patch("app.modules.catalog.repository.get_asset_by_id", return_value=asset),
        patch("app.modules.agreements.service.ensure_agreement_exists", return_value=None),
        patch(
            "app.modules.catalog.repository.insert_asset_agreement_if_absent",
            return_value=None,
        ),
        patch("app.modules.catalog.repository.get_asset_agreement_link", return_value=None),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        resp = client.put(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf=csrf),
        )

    assert resp.status_code == 409
    assert resp.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert resp.json()["code"] == "link_conflict"
    mock_audit.assert_not_called()


def test_delete_asset_agreement_204_with_audit_and_missing_link_404() -> None:
    engine, conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.OWNER)
    asset = _asset_rec(org.id)
    agreement = _agreement_rec(org.id)
    link = _link_rec(org.id, asset.id, agreement.id)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org, Role.OWNER),
        ),
        patch("app.modules.catalog.repository.get_asset_by_id", return_value=asset),
        patch("app.modules.agreements.service.ensure_agreement_exists", return_value=None),
        patch(
            "app.modules.catalog.repository.delete_asset_agreement_link",
            side_effect=[link, None],
        ),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        first = client.delete(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf=csrf, req_id="req-aa-del"),
        )
        assert first.status_code == 204
        assert mock_audit.call_args.args == (conn,)
        assert mock_audit.call_args.kwargs["action"] == AuditAction.ASSET_AGREEMENT_UNLINKED
        assert mock_audit.call_args.kwargs["entity_type"] == AuditEntityType.ASSET_AGREEMENT
        assert mock_audit.call_args.kwargs["entity_id"] == link.id
        assert mock_audit.call_args.kwargs["before"] == {
            "id": link.id,
            "asset_id": asset.id,
            "agreement_id": agreement.id,
        }
        assert mock_audit.call_args.kwargs["after"] is None
        assert mock_audit.call_args.kwargs["request_id"] == "req-aa-del"

        mock_audit.reset_mock()
        second = client.delete(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf=csrf),
        )
        assert second.status_code == 404
        assert second.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        assert second.json()["code"] == "asset_agreement_not_found"
        mock_audit.assert_not_called()

        # Verify malformed X-Request-ID falls back to UUIDv4 on unlink too.
        with patch(
            "app.modules.catalog.repository.delete_asset_agreement_link",
            return_value=link,
        ):
            third = client.delete(
                f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
                headers=_headers(csrf=csrf, req_id="invalid\nreq-id"),
            )
            assert third.status_code == 204
            assert uuid.UUID(mock_audit.call_args.kwargs["request_id"]).version == 4


def test_missing_or_cross_tenant_asset_or_agreement_returns_404_without_audit() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.OWNER)
    asset = _asset_rec(org.id)
    foreign_id = uuid.uuid4()
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org, Role.OWNER),
        ),
        patch("app.modules.catalog.repository.insert_asset_agreement_if_absent") as mock_ins,
        patch("app.modules.catalog.repository.delete_asset_agreement_link") as mock_del,
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        # Missing/foreign asset -> 404 asset_not_found
        with patch("app.modules.catalog.repository.get_asset_by_id", return_value=None):
            put_a = client.put(
                f"/api/v1/assets/{foreign_id}/agreements/{uuid.uuid4()}",
                headers=_headers(csrf=csrf),
            )
            del_a = client.delete(
                f"/api/v1/assets/{foreign_id}/agreements/{uuid.uuid4()}",
                headers=_headers(csrf=csrf),
            )
        assert put_a.status_code == 404 and put_a.json()["code"] == "asset_not_found"
        assert del_a.status_code == 404 and del_a.json()["code"] == "asset_not_found"

        # Missing/foreign agreement -> 404 agreement_not_found
        with (
            patch("app.modules.catalog.repository.get_asset_by_id", return_value=asset),
            patch("app.modules.agreements.repository.get_agreement_by_id", return_value=None),
        ):
            put_ag = client.put(
                f"/api/v1/assets/{asset.id}/agreements/{foreign_id}",
                headers=_headers(csrf=csrf),
            )
            del_ag = client.delete(
                f"/api/v1/assets/{asset.id}/agreements/{foreign_id}",
                headers=_headers(csrf=csrf),
            )
        assert put_ag.status_code == 404 and put_ag.json()["code"] == "agreement_not_found"
        assert del_ag.status_code == 404 and del_ag.json()["code"] == "agreement_not_found"

        mock_ins.assert_not_called()
        mock_del.assert_not_called()
        mock_audit.assert_not_called()


@pytest.mark.parametrize(
    ("role", "expected_put", "expected_delete"),
    [
        (Role.OWNER, 201, 204),
        (Role.ADMIN, 201, 204),
        (Role.MANAGER, 201, 204),
        (Role.RIGHTS_REVIEWER, 403, 403),
        (Role.VIEWER, 403, 403),
    ],
)
def test_asset_agreement_link_and_unlink_enforce_rbac(
    role: Role,
    expected_put: int,
    expected_delete: int,
) -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=role)
    asset = _asset_rec(org.id)
    agreement = _agreement_rec(org.id)
    link = _link_rec(org.id, asset.id, agreement.id)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org, role),
        ),
        patch("app.modules.catalog.repository.get_asset_by_id", return_value=asset),
        patch("app.modules.agreements.service.ensure_agreement_exists", return_value=None),
        patch(
            "app.modules.catalog.repository.insert_asset_agreement_if_absent",
            return_value=link,
        ),
        patch("app.modules.catalog.repository.delete_asset_agreement_link", return_value=link),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        put_resp = client.put(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf=csrf),
        )
        del_resp = client.delete(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf=csrf),
        )

    assert put_resp.status_code == expected_put
    assert del_resp.status_code == expected_delete
    if expected_put == 403:
        mock_audit.assert_not_called()


def test_asset_agreement_auth_csrf_origin_and_stale_role_guards() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.MANAGER)
    asset = _asset_rec(org.id)
    agreement = _agreement_rec(org.id)
    demoted = UserMembershipRecord(
        membership_id=mem.membership_id,
        org_id=org.id,
        org_name=org.name,
        org_timezone=org.timezone,
        org_is_demo=False,
        org_expires_at=None,
        role=Role.VIEWER.value,
        created_at=mem.created_at,
    )
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            side_effect=[mem, demoted, mem, demoted],
        ),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=org),
        patch("app.modules.catalog.repository.insert_asset_agreement_if_absent") as mock_ins,
        patch("app.modules.catalog.repository.delete_asset_agreement_link") as mock_del,
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        # Unauthenticated -> 401.
        assert (
            client.put(
                f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
                headers=_headers(),
            ).status_code
            == 401
        )
        assert (
            client.delete(
                f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
                headers=_headers(),
            ).status_code
            == 401
        )

        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        bad_origin = client.put(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(origin="https://evil.example", csrf=csrf),
        )
        assert bad_origin.status_code == 403 and bad_origin.json()["code"] == "origin_not_allowed"

        bad_csrf = client.delete(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf="wrong-csrf"),
        )
        assert bad_csrf.status_code == 403 and bad_csrf.json()["code"] == "csrf_invalid"

        stale_put = client.put(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf=csrf),
        )
        stale_del = client.delete(
            f"/api/v1/assets/{asset.id}/agreements/{agreement.id}",
            headers=_headers(csrf=csrf),
        )
        assert stale_put.status_code == 403 and stale_put.json()["code"] == "forbidden"
        assert stale_del.status_code == 403 and stale_del.json()["code"] == "forbidden"

        mock_ins.assert_not_called()
        mock_del.assert_not_called()
        mock_audit.assert_not_called()
