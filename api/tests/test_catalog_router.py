import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine

from app.core.config import Settings
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE
from app.core.pagination import Cursor, decode_cursor, encode_cursor
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    hash_token,
)
from app.main import create_app
from app.modules.audit.schemas import AuditAction
from app.modules.catalog.repository import BrandRecord, CampaignRecord, CreatorRecord
from app.modules.identity.permissions import Role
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


def _brand_rec(org_id: uuid.UUID, **overrides: Any) -> BrandRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "name": "Acme Brand",
        "contact": {"email": "team@acme.example"},
        "notes": "Initial",
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return BrandRecord(**data)


def _creator_rec(org_id: uuid.UUID, **overrides: Any) -> CreatorRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "name": "Maya",
        "handles": [{"platform": "instagram", "handle": "@maya"}],
        "contact": {"email": "maya@example.com"},
        "notes": "VIP",
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return CreatorRecord(**data)


def _campaign_rec(org_id: uuid.UUID, brand_id: uuid.UUID, **overrides: Any) -> CampaignRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "brand_id": brand_id,
        "name": "Spring 2027",
        "start_date": date(2027, 3, 1),
        "end_date": date(2027, 3, 31),
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return CampaignRecord(**data)


def test_catalog_and_audit_routes_registered_once_with_no_hard_deletes() -> None:
    app = create_app(
        settings=_make_settings(),
        engine=_fake_engine()[0],
        startup_check=lambda _eng: None,
    )
    route_pairs: list[tuple[str, str]] = []
    for route in app.routes:
        path = getattr(route, "path", "")
        methods: set[str] = getattr(route, "methods", set())
        if path.startswith(
            ("/api/v1/brands", "/api/v1/creators", "/api/v1/campaigns", "/api/v1/audit")
        ):
            for method in sorted(methods):
                route_pairs.append((method, path))

    assert len(route_pairs) == len(set(route_pairs)), f"Duplicate routes: {route_pairs}"

    paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith(
            ("/api/v1/brands", "/api/v1/creators", "/api/v1/campaigns", "/api/v1/audit")
        )
    }
    assert paths == {
        "/api/v1/brands": ["get", "post"],
        "/api/v1/brands/{brand_id}": ["get", "patch"],
        "/api/v1/creators": ["get", "post"],
        "/api/v1/creators/{creator_id}": ["get", "patch"],
        "/api/v1/campaigns": ["get", "post"],
        "/api/v1/campaigns/{campaign_id}": ["get", "patch"],
        "/api/v1/campaigns/{campaign_id}/creators": ["get"],
        "/api/v1/campaigns/{campaign_id}/creators/{creator_id}": ["delete", "put"],
        "/api/v1/audit": ["get"],
    }


def test_catalog_reads_require_auth_paginate_filter_and_return_404() -> None:
    engine, _conn = _fake_engine()
    raw_token, _csrf, sess, org, mem = _session_fixtures(role=Role.VIEWER)
    ts = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    b1 = _brand_rec(org.id, id=uuid.UUID("00000000-0000-0000-0000-000000000002"), created_at=ts)
    b2 = _brand_rec(org.id, id=uuid.UUID("00000000-0000-0000-0000-000000000001"), created_at=ts)
    cr1 = _creator_rec(org.id, created_at=ts)
    cm1 = _campaign_rec(org.id, b1.id, created_at=ts)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with TestClient(app, base_url=_ORIGIN) as client:
        for path in (
            "/api/v1/brands",
            f"/api/v1/brands/{b1.id}",
            "/api/v1/creators",
            f"/api/v1/creators/{cr1.id}",
            "/api/v1/campaigns",
            f"/api/v1/campaigns/{cm1.id}",
        ):
            unauth = client.get(path, headers=_headers())
            assert unauth.status_code == 401
            assert unauth.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        cursor_in = encode_cursor(ts + timedelta(seconds=1), uuid.uuid4())
        foreign_org_id = uuid.uuid4()

        with (
            patch(
                "app.modules.identity.repository.get_active_session_by_token_hash",
                return_value=sess,
            ),
            patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
            patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
            patch("app.modules.catalog.repository.list_brands", return_value=[b1, b2]) as lb,
            patch("app.modules.catalog.repository.list_creators", return_value=[cr1]) as lc,
            patch("app.modules.catalog.repository.list_campaigns", return_value=[cm1]) as lcm,
            patch("app.modules.catalog.repository.get_brand_by_id", side_effect=[b1, None]),
            patch("app.modules.catalog.repository.get_creator_by_id", side_effect=[cr1, None]),
            patch("app.modules.catalog.repository.get_campaign_by_id", side_effect=[cm1, None]),
        ):
            # Brands list with cursor + limit + ignored client org_id.
            rb = client.get(
                f"/api/v1/brands?limit=1&cursor={cursor_in}&org_id={foreign_org_id}",
                headers=_headers(),
            )
            assert rb.status_code == 200
            assert [item["id"] for item in rb.json()["items"]] == [str(b1.id)]
            assert decode_cursor(rb.json()["next_cursor"]) == Cursor(created_at=ts, id=b1.id)
            assert lb.call_args.kwargs["org_id"] == org.id
            assert lb.call_args.kwargs["limit"] == 1

            # Creators list.
            rc = client.get("/api/v1/creators?limit=10", headers=_headers())
            assert rc.status_code == 200
            assert [item["id"] for item in rc.json()["items"]] == [str(cr1.id)]
            assert lc.call_args.kwargs["org_id"] == org.id
            assert lc.call_args.kwargs["limit"] == 10

            # Campaigns list with brand_id filter.
            rcm = client.get(f"/api/v1/campaigns?brand_id={b1.id}&limit=5", headers=_headers())
            assert rcm.status_code == 200
            assert [item["id"] for item in rcm.json()["items"]] == [str(cm1.id)]
            assert lcm.call_args.kwargs["org_id"] == org.id
            assert lcm.call_args.kwargs["brand_id"] == b1.id
            assert lcm.call_args.kwargs["limit"] == 5

            # Invalid limit -> 422, invalid cursor -> 400.
            for bad_path in ("/api/v1/brands?limit=0", "/api/v1/creators?limit=101"):
                bad_lim = client.get(bad_path, headers=_headers())
                assert bad_lim.status_code == 422
                assert bad_lim.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
            bad_cur = client.get("/api/v1/campaigns?cursor=bad", headers=_headers())
            assert bad_cur.status_code == 400
            assert bad_cur.json()["code"] == "invalid_cursor"

            # Detail GETs: 200 then 404 (missing/cross-tenant).
            assert client.get(f"/api/v1/brands/{b1.id}", headers=_headers()).status_code == 200
            b404 = client.get(f"/api/v1/brands/{uuid.uuid4()}", headers=_headers())
            assert b404.status_code == 404 and b404.json()["code"] == "brand_not_found"

            assert client.get(f"/api/v1/creators/{cr1.id}", headers=_headers()).status_code == 200
            c404 = client.get(f"/api/v1/creators/{uuid.uuid4()}", headers=_headers())
            assert c404.status_code == 404 and c404.json()["code"] == "creator_not_found"

            assert client.get(f"/api/v1/campaigns/{cm1.id}", headers=_headers()).status_code == 200
            cm404 = client.get(f"/api/v1/campaigns/{uuid.uuid4()}", headers=_headers())
            assert cm404.status_code == 404 and cm404.json()["code"] == "campaign_not_found"


def test_catalog_post_and_patch_succeed_and_forward_request_id_and_audit() -> None:
    engine, conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.MANAGER)
    brand = _brand_rec(org.id)
    brand_upd = _brand_rec(org.id, id=brand.id, name="Acme Updated")
    creator = _creator_rec(org.id)
    creator_upd = _creator_rec(org.id, id=creator.id, notes=None)
    campaign = _campaign_rec(org.id, brand.id)
    campaign_upd = _campaign_rec(org.id, brand.id, id=campaign.id, end_date=None)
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
        ),
        patch("app.modules.catalog.repository.create_brand", return_value=brand),
        patch("app.modules.catalog.repository.get_brand_by_id", return_value=brand),
        patch("app.modules.catalog.repository.get_brand_for_update", return_value=brand),
        patch("app.modules.catalog.repository.update_brand", return_value=brand_upd),
        patch("app.modules.catalog.repository.create_creator", return_value=creator),
        patch("app.modules.catalog.repository.get_creator_for_update", return_value=creator),
        patch("app.modules.catalog.repository.update_creator", return_value=creator_upd),
        patch("app.modules.catalog.repository.create_campaign", return_value=campaign),
        patch("app.modules.catalog.repository.get_campaign_for_update", return_value=campaign),
        patch("app.modules.catalog.repository.update_campaign", return_value=campaign_upd),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        r_bc = client.post(
            "/api/v1/brands",
            json={"name": "Acme Brand", "contact": {"email": "team@acme.example"}},
            headers=_headers(csrf=csrf, req_id="req-bc"),
        )
        assert r_bc.status_code == 201 and r_bc.json()["id"] == str(brand.id)

        r_bu = client.patch(
            f"/api/v1/brands/{brand.id}",
            json={"name": "Acme Updated"},
            headers=_headers(csrf=csrf, req_id="req-bu"),
        )
        assert r_bu.status_code == 200 and r_bu.json()["name"] == "Acme Updated"

        r_cc = client.post(
            "/api/v1/creators",
            json={"name": "Maya", "handles": [{"platform": "instagram", "handle": "@maya"}]},
            headers=_headers(csrf=csrf, req_id="req-cc"),
        )
        assert r_cc.status_code == 201 and r_cc.json()["id"] == str(creator.id)

        r_cu = client.patch(
            f"/api/v1/creators/{creator.id}",
            json={"notes": None},
            headers=_headers(csrf=csrf, req_id="req-cu"),
        )
        assert r_cu.status_code == 200 and r_cu.json()["notes"] is None

        r_cmc = client.post(
            "/api/v1/campaigns",
            json={
                "brand_id": str(brand.id),
                "name": "Spring 2027",
                "start_date": "2027-03-01",
                "end_date": "2027-03-31",
            },
            headers=_headers(csrf=csrf, req_id="req-cmc"),
        )
        assert r_cmc.status_code == 201 and r_cmc.json()["id"] == str(campaign.id)

        r_cmu = client.patch(
            f"/api/v1/campaigns/{campaign.id}",
            json={"end_date": None},
            headers=_headers(csrf=csrf, req_id="req-cmu"),
        )
        assert r_cmu.status_code == 200 and r_cmu.json()["end_date"] is None

    assert mock_audit.call_count == 6
    expected_actions = [
        (AuditAction.BRAND_CREATED, "req-bc"),
        (AuditAction.BRAND_UPDATED, "req-bu"),
        (AuditAction.CREATOR_CREATED, "req-cc"),
        (AuditAction.CREATOR_UPDATED, "req-cu"),
        (AuditAction.CAMPAIGN_CREATED, "req-cmc"),
        (AuditAction.CAMPAIGN_UPDATED, "req-cmu"),
    ]
    for call, (action, req_id) in zip(mock_audit.call_args_list, expected_actions, strict=True):
        assert call.args == (conn,)
        assert call.kwargs["action"] == action
        assert call.kwargs["request_id"] == req_id


@pytest.mark.parametrize("role", [Role.RIGHTS_REVIEWER, Role.VIEWER])
def test_catalog_writes_forbid_unauthorized_roles(role: Role) -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, _org, mem = _session_fixtures(role=role)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )
    some_id = uuid.uuid4()
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        for method, path, body in (
            ("POST", "/api/v1/brands", {"name": "A"}),
            ("PATCH", f"/api/v1/brands/{some_id}", {"name": "B"}),
            ("POST", "/api/v1/creators", {"name": "C"}),
            ("PATCH", f"/api/v1/creators/{some_id}", {"name": "D"}),
            ("POST", "/api/v1/campaigns", {"brand_id": str(some_id), "name": "E"}),
            ("PATCH", f"/api/v1/campaigns/{some_id}", {"name": "F"}),
        ):
            resp = client.request(method, path, json=body, headers=_headers(csrf=csrf))
            assert resp.status_code == 403
            assert resp.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
            assert resp.json()["code"] == "forbidden"
        mock_audit.assert_not_called()


def test_catalog_writes_enforce_csrf_origin_validation_and_merged_dates() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.OWNER)
    existing_campaign = _campaign_rec(
        org.id,
        uuid.uuid4(),
        start_date=date(2027, 3, 10),
        end_date=date(2027, 3, 20),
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
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch(
            "app.modules.identity.service.lock_org_and_authorize",
            return_value=(org, Role.OWNER),
        ),
        patch(
            "app.modules.catalog.repository.get_campaign_for_update",
            return_value=existing_campaign,
        ),
        patch("app.modules.catalog.repository.update_campaign") as mock_update,
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        bad_origin = client.post(
            "/api/v1/brands",
            json={"name": "Acme"},
            headers=_headers(origin="https://evil.example", csrf=csrf),
        )
        assert bad_origin.status_code == 403 and bad_origin.json()["code"] == "origin_not_allowed"

        bad_csrf = client.post(
            "/api/v1/brands",
            json={"name": "Acme"},
            headers=_headers(csrf="wrong-csrf"),
        )
        assert bad_csrf.status_code == 403 and bad_csrf.json()["code"] == "csrf_invalid"

        # Client-supplied org_id rejected by extra="forbid"; empty PATCH rejected.
        bad_org = client.post(
            "/api/v1/brands",
            json={"name": "Acme", "org_id": str(uuid.uuid4())},
            headers=_headers(csrf=csrf),
        )
        assert bad_org.status_code == 422
        assert bad_org.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

        empty_patch = client.patch(
            f"/api/v1/creators/{uuid.uuid4()}",
            json={},
            headers=_headers(csrf=csrf),
        )
        assert empty_patch.status_code == 422

        # Merged campaign date validation fails cleanly with 422 before update or audit.
        bad_date = client.patch(
            f"/api/v1/campaigns/{existing_campaign.id}",
            json={"end_date": "2027-03-01"},
            headers=_headers(csrf=csrf),
        )
        assert bad_date.status_code == 422
        assert bad_date.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        assert bad_date.json()["code"] == "invalid_date_range"
        mock_update.assert_not_called()
        mock_audit.assert_not_called()
