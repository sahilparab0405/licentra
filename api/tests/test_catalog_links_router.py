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
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    hash_token,
)
from app.main import create_app
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import repository, service
from app.modules.catalog.repository import CampaignCreatorRecord, CampaignRecord, CreatorRecord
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
    *, origin: str | None = _ORIGIN, csrf: str | None = None, req_id: str | None = None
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


def _campaign_rec(org_id: uuid.UUID) -> CampaignRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    return CampaignRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        brand_id=uuid.uuid4(),
        name="Spring",
        start_date=date(2027, 3, 1),
        end_date=date(2027, 3, 31),
        created_at=now,
        updated_at=now,
        created_by=uuid.uuid4(),
    )


def _creator_rec(org_id: uuid.UUID) -> CreatorRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    return CreatorRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        name="Maya",
        handles=[{"platform": "instagram", "handle": "@maya"}],
        contact={"email": "maya@example.com"},
        notes=None,
        created_at=now,
        updated_at=now,
        created_by=uuid.uuid4(),
    )


def _link_rec(
    org_id: uuid.UUID, campaign_id: uuid.UUID, creator_id: uuid.UUID
) -> CampaignCreatorRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    return CampaignCreatorRecord(
        id=uuid.uuid4(),
        org_id=org_id,
        campaign_id=campaign_id,
        creator_id=creator_id,
        created_at=now,
        created_by=uuid.uuid4(),
    )


def _compile_sql(stmt: Any) -> tuple[str, dict[str, Any]]:
    compiled = stmt.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    return str(compiled), dict(compiled.params)


def test_only_campaign_creator_routes_registered_under_campaigns() -> None:
    app = create_app(
        settings=_make_settings(),
        engine=_fake_engine()[0],
        startup_check=lambda _eng: None,
    )
    campaign_paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/campaigns")
    }
    assert campaign_paths == {
        "/api/v1/campaigns": ["get", "post"],
        "/api/v1/campaigns/{campaign_id}": ["get", "patch"],
        "/api/v1/campaigns/{campaign_id}/creators": ["get"],
        "/api/v1/campaigns/{campaign_id}/creators/{creator_id}": ["delete", "put"],
    }


def test_campaign_creator_repository_sql_conflict_and_org_scoping() -> None:
    conn = MagicMock(spec=Connection)
    result = MagicMock()
    result.one_or_none.return_value = None
    result.all.return_value = []
    conn.execute.return_value = result

    org_id = uuid.uuid4()
    campaign_id = uuid.uuid4()
    creator_id = uuid.uuid4()

    repository.insert_campaign_creator_if_absent(
        conn,
        link_id=uuid.uuid4(),
        org_id=org_id,
        campaign_id=campaign_id,
        creator_id=creator_id,
        created_by=uuid.uuid4(),
    )
    ins_sql, ins_params = _compile_sql(conn.execute.call_args.args[0])
    assert (
        "ON CONFLICT ON CONSTRAINT uq_campaign_creators_org_campaign_creator DO NOTHING" in ins_sql
    )
    assert "RETURNING" in ins_sql
    assert org_id in ins_params.values()

    repository.get_campaign_creator_link(
        conn, org_id=org_id, campaign_id=campaign_id, creator_id=creator_id
    )
    get_sql, get_params = _compile_sql(conn.execute.call_args.args[0])
    assert "campaign_creators.org_id =" in get_sql
    assert "campaign_creators.campaign_id =" in get_sql
    assert "campaign_creators.creator_id =" in get_sql
    assert org_id in get_params.values()

    repository.delete_campaign_creator_link(
        conn, org_id=org_id, campaign_id=campaign_id, creator_id=creator_id
    )
    del_sql, del_params = _compile_sql(conn.execute.call_args.args[0])
    assert "DELETE FROM campaign_creators" in del_sql
    assert "campaign_creators.org_id =" in del_sql
    assert "campaign_creators.campaign_id =" in del_sql
    assert "campaign_creators.creator_id =" in del_sql
    assert "RETURNING" in del_sql
    assert org_id in del_params.values()

    repository.list_creators_for_campaign(conn, org_id=org_id, campaign_id=campaign_id)
    list_sql, list_params = _compile_sql(conn.execute.call_args.args[0])
    assert "campaign_creators.org_id =" in list_sql
    assert "creators.org_id =" in list_sql
    assert "campaign_creators.campaign_id =" in list_sql
    assert org_id in list_params.values()

    # Only campaign_creators link removal exists; catalog entities have zero hard-delete helpers.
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


def test_put_link_creates_201_with_atomic_audit_and_is_idempotent_200() -> None:
    engine, conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.MANAGER)
    campaign = _campaign_rec(org.id)
    creator = _creator_rec(org.id)
    link = _link_rec(org.id, campaign.id, creator.id)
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
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=campaign),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=creator),
        patch(
            "app.modules.catalog.repository.insert_campaign_creator_if_absent",
            side_effect=[link, None],
        ),
        patch("app.modules.catalog.repository.get_campaign_creator_link", return_value=link),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        first = client.put(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}?org_id={uuid.uuid4()}",
            headers=_headers(csrf=csrf, req_id="req-link-1"),
        )
        assert first.status_code == 201
        assert first.json()["id"] == str(link.id)
        assert first.json()["org_id"] == str(org.id)
        assert mock_auth.call_args.args[0] is conn
        assert mock_auth.call_args.args[2] == Action.EDIT_CATALOG_AND_ASSETS
        mock_audit.assert_called_once()
        assert mock_audit.call_args.args == (conn,)
        assert mock_audit.call_args.kwargs["action"] == AuditAction.CAMPAIGN_CREATOR_LINKED
        assert mock_audit.call_args.kwargs["entity_type"] == AuditEntityType.CAMPAIGN_CREATOR
        assert mock_audit.call_args.kwargs["before"] is None
        assert mock_audit.call_args.kwargs["after"] == {
            "id": link.id,
            "campaign_id": campaign.id,
            "creator_id": creator.id,
        }
        assert mock_audit.call_args.kwargs["request_id"] == "req-link-1"

        mock_audit.reset_mock()
        second = client.put(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf=csrf, req_id="bad\nheader"),
        )
        assert second.status_code == 200
        assert second.json()["id"] == str(link.id)
        mock_audit.assert_not_called()


def test_put_link_concurrent_delete_race_returns_409_without_audit() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.ADMIN)
    campaign = _campaign_rec(org.id)
    creator = _creator_rec(org.id)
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
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=campaign),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=creator),
        patch(
            "app.modules.catalog.repository.insert_campaign_creator_if_absent", return_value=None
        ),
        patch("app.modules.catalog.repository.get_campaign_creator_link", return_value=None),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        resp = client.put(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf=csrf),
        )

    assert resp.status_code == 409
    assert resp.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
    assert resp.json()["code"] == "link_conflict"
    mock_audit.assert_not_called()


def test_delete_unlink_204_with_audit_and_missing_link_404() -> None:
    engine, conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.OWNER)
    campaign = _campaign_rec(org.id)
    creator = _creator_rec(org.id)
    link = _link_rec(org.id, campaign.id, creator.id)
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
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=campaign),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=creator),
        patch(
            "app.modules.catalog.repository.delete_campaign_creator_link",
            side_effect=[link, None],
        ),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        first = client.delete(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf=csrf),
        )
        assert first.status_code == 204
        assert mock_audit.call_args.args == (conn,)
        assert mock_audit.call_args.kwargs["action"] == AuditAction.CAMPAIGN_CREATOR_UNLINKED
        assert mock_audit.call_args.kwargs["entity_type"] == AuditEntityType.CAMPAIGN_CREATOR
        assert mock_audit.call_args.kwargs["before"] == {
            "id": link.id,
            "campaign_id": campaign.id,
            "creator_id": creator.id,
        }
        assert mock_audit.call_args.kwargs["after"] is None
        assert uuid.UUID(mock_audit.call_args.kwargs["request_id"]).version == 4

        mock_audit.reset_mock()
        second = client.delete(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf=csrf),
        )
        assert second.status_code == 404
        assert second.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        assert second.json()["code"] == "campaign_creator_not_found"
        mock_audit.assert_not_called()


def test_list_linked_creators_and_missing_entities_return_404() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.VIEWER)
    campaign = _campaign_rec(org.id)
    creator = _creator_rec(org.id)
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
            "app.modules.catalog.repository.get_campaign_by_id",
            side_effect=[campaign, None],
        ),
        patch(
            "app.modules.catalog.repository.list_creators_for_campaign",
            return_value=[creator],
        ) as mock_list,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        ok = client.get(f"/api/v1/campaigns/{campaign.id}/creators", headers=_headers())
        assert ok.status_code == 200
        assert len(ok.json()) == 1
        assert ok.json()[0]["id"] == str(creator.id)
        assert mock_list.call_args.kwargs["org_id"] == org.id

        missing = client.get(f"/api/v1/campaigns/{uuid.uuid4()}/creators", headers=_headers())
        assert missing.status_code == 404
        assert missing.json()["code"] == "campaign_not_found"

    # Write routes reject missing/cross-tenant campaign or creator with 404 and no audit.
    raw_tok_o, csrf_o, sess_o, org_o, mem_o = _session_fixtures(role=Role.OWNER)
    cmp_o = _campaign_rec(org_o.id)
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess_o,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem_o]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem_o),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org_o, Role.OWNER),
        ),
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=cmp_o),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=None),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_tok_o)
        client.cookies.set(CSRF_COOKIE_NAME, csrf_o)
        put_404 = client.put(
            f"/api/v1/campaigns/{cmp_o.id}/creators/{uuid.uuid4()}",
            headers=_headers(csrf=csrf_o),
        )
        del_404 = client.delete(
            f"/api/v1/campaigns/{cmp_o.id}/creators/{uuid.uuid4()}",
            headers=_headers(csrf=csrf_o),
        )
        assert put_404.status_code == 404 and put_404.json()["code"] == "creator_not_found"
        assert del_404.status_code == 404 and del_404.json()["code"] == "creator_not_found"
        mock_audit.assert_not_called()


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        (Role.OWNER, 201),
        (Role.ADMIN, 201),
        (Role.MANAGER, 201),
        (Role.RIGHTS_REVIEWER, 403),
        (Role.VIEWER, 403),
    ],
)
def test_link_and_unlink_enforce_rbac_and_csrf_origin(
    role: Role,
    expected_status: int,
) -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=role)
    campaign = _campaign_rec(org.id)
    creator = _creator_rec(org.id)
    link = _link_rec(org.id, campaign.id, creator.id)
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
        patch("app.modules.catalog.repository.get_campaign_by_id", return_value=campaign),
        patch("app.modules.catalog.repository.get_creator_by_id", return_value=creator),
        patch(
            "app.modules.catalog.repository.insert_campaign_creator_if_absent", return_value=link
        ),
        patch("app.modules.catalog.repository.delete_campaign_creator_link", return_value=link),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        put_resp = client.put(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf=csrf),
        )
        del_resp = client.delete(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf=csrf),
        )

    assert put_resp.status_code == expected_status
    assert del_resp.status_code == (204 if expected_status == 201 else 403)
    if expected_status == 403:
        mock_audit.assert_not_called()


def test_stale_role_and_bad_csrf_block_link_and_unlink() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.MANAGER)
    campaign = _campaign_rec(org.id)
    creator = _creator_rec(org.id)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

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
        patch("app.modules.catalog.repository.insert_campaign_creator_if_absent") as mock_ins,
        patch("app.modules.catalog.repository.delete_campaign_creator_link") as mock_del,
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        bad_origin = client.put(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(origin="https://evil.example", csrf=csrf),
        )
        assert bad_origin.status_code == 403
        assert bad_origin.json()["code"] == "origin_not_allowed"

        bad_csrf = client.put(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf="wrong-csrf"),
        )
        assert bad_csrf.status_code == 403
        assert bad_csrf.json()["code"] == "csrf_invalid"

        stale_put = client.put(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf=csrf),
        )
        stale_del = client.delete(
            f"/api/v1/campaigns/{campaign.id}/creators/{creator.id}",
            headers=_headers(csrf=csrf),
        )
        assert stale_put.status_code == 403 and stale_put.json()["code"] == "forbidden"
        assert stale_del.status_code == 403 and stale_del.json()["code"] == "forbidden"
        mock_ins.assert_not_called()
        mock_del.assert_not_called()
        mock_audit.assert_not_called()
