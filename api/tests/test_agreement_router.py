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
from app.modules.agreements.repository import AgreementRecord
from app.modules.audit.schemas import AuditAction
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


def _agreement_rec(org_id: uuid.UUID, **overrides: Any) -> AgreementRecord:
    now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    data: dict[str, Any] = {
        "id": uuid.uuid4(),
        "org_id": org_id,
        "brand_id": uuid.uuid4(),
        "creator_id": uuid.uuid4(),
        "campaign_id": uuid.uuid4(),
        "title": "Spring Master Deal",
        "signed_on": date(2027, 1, 15),
        "timezone": "Asia/Kolkata",
        "status": "draft",
        "created_at": now,
        "updated_at": now,
        "created_by": uuid.uuid4(),
    }
    data.update(overrides)
    return AgreementRecord(**data)


def test_agreement_routes_registered_once_without_patch_or_delete() -> None:
    app = create_app(
        settings=_make_settings(),
        engine=_fake_engine()[0],
        startup_check=lambda _eng: None,
    )
    route_pairs: list[tuple[str, str]] = []
    for route in app.routes:
        path = getattr(route, "path", "")
        methods: set[str] = getattr(route, "methods", set())
        if path.startswith("/api/v1/agreements") or path.startswith("/api/v1/documents"):
            for method in sorted(methods):
                route_pairs.append((method, path))

    assert len(route_pairs) == len(set(route_pairs)), f"Duplicate routes: {route_pairs}"

    agreement_paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/agreements")
    }
    assert agreement_paths == {
        "/api/v1/agreements": ["get", "post"],
        "/api/v1/agreements/{agreement_id}": ["get"],
        "/api/v1/agreements/{agreement_id}/categories": ["get"],
        "/api/v1/agreements/{agreement_id}/categories/{category}": ["put"],
        "/api/v1/agreements/{agreement_id}/documents": ["post"],
        "/api/v1/agreements/{agreement_id}/draft-terms": ["get", "post"],
        "/api/v1/agreements/{agreement_id}/publish": ["post"],
        "/api/v1/agreements/{agreement_id}/relations": ["get", "post"],
        "/api/v1/agreements/{agreement_id}/versions": ["get"],
    }

    document_paths = {
        path: sorted(methods.keys())
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/documents")
    }
    assert document_paths == {
        "/api/v1/documents/{document_id}": ["get"],
        "/api/v1/documents/{document_id}/blocks": ["get"],
        "/api/v1/documents/{document_id}/extract": ["post"],
        "/api/v1/documents/{document_id}/file": ["get"],
        "/api/v1/documents/{document_id}/pages": ["get"],
    }


def test_agreement_reads_require_auth_paginate_and_return_404() -> None:
    engine, _conn = _fake_engine()
    raw_token, _csrf, sess, org, mem = _session_fixtures(role=Role.VIEWER)
    ts = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
    a1 = _agreement_rec(org.id, id=uuid.UUID("00000000-0000-0000-0000-000000000002"), created_at=ts)
    a2 = _agreement_rec(org.id, id=uuid.UUID("00000000-0000-0000-0000-000000000001"), created_at=ts)
    app = create_app(
        settings=_make_settings(),
        engine=engine,
        startup_check=lambda _eng: None,
    )

    with TestClient(app, base_url=_ORIGIN) as client:
        for path in ("/api/v1/agreements", f"/api/v1/agreements/{a1.id}"):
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
            patch("app.modules.agreements.repository.list_agreements", return_value=[a1, a2]) as la,
            patch("app.modules.agreements.repository.get_agreement_by_id", side_effect=[a1, None]),
        ):
            r_list = client.get(
                f"/api/v1/agreements?limit=1&cursor={cursor_in}&org_id={foreign_org_id}",
                headers=_headers(),
            )
            assert r_list.status_code == 200
            body = r_list.json()
            assert [item["id"] for item in body["items"]] == [str(a1.id)]
            assert decode_cursor(body["next_cursor"]) == Cursor(created_at=ts, id=a1.id)
            assert la.call_args.kwargs["org_id"] == org.id
            assert la.call_args.kwargs["limit"] == 1

            bad_lim = client.get("/api/v1/agreements?limit=101", headers=_headers())
            assert bad_lim.status_code == 422
            assert bad_lim.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

            bad_cur = client.get("/api/v1/agreements?cursor=bad", headers=_headers())
            assert bad_cur.status_code == 400
            assert bad_cur.json()["code"] == "invalid_cursor"

            r_get = client.get(f"/api/v1/agreements/{a1.id}", headers=_headers())
            assert r_get.status_code == 200
            assert r_get.json()["id"] == str(a1.id)

            r_404 = client.get(f"/api/v1/agreements/{uuid.uuid4()}", headers=_headers())
            assert r_404.status_code == 404
            assert r_404.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
            assert r_404.json()["code"] == "agreement_not_found"


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        (Role.OWNER, 201),
        (Role.ADMIN, 201),
        (Role.MANAGER, 201),
        (Role.RIGHTS_REVIEWER, 403),  # Has UPLOAD_AGREEMENTS, NOT EDIT_CATALOG_AND_ASSETS
        (Role.VIEWER, 403),
    ],
)
def test_post_agreement_uses_edit_catalog_rbac_not_upload_agreements(
    role: Role,
    expected_status: int,
) -> None:
    engine, conn = _fake_engine()
    raw_token, csrf, sess, org, mem = _session_fixtures(role=role)
    created = _agreement_rec(org.id)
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
        ) as mock_auth,
        patch("app.modules.catalog.service.ensure_brand_exists"),
        patch("app.modules.catalog.service.ensure_creator_exists"),
        patch("app.modules.catalog.service.ensure_campaign_exists"),
        patch("app.modules.agreements.repository.insert_agreement", return_value=created),
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        resp = client.post(
            "/api/v1/agreements",
            json={
                "brand_id": str(created.brand_id),
                "creator_id": str(created.creator_id),
                "campaign_id": str(created.campaign_id),
                "title": "Spring Master Deal",
                "signed_on": "2027-01-15",
                "timezone": "Asia/Kolkata",
                "status": "draft",
            },
            headers=_headers(csrf=csrf, req_id="req-agr-1"),
        )

    assert resp.status_code == expected_status
    if expected_status == 201:
        assert resp.json()["id"] == str(created.id)
        assert mock_auth.call_args.args == (
            conn,
            mock_auth.call_args.args[1],
            Action.EDIT_CATALOG_AND_ASSETS,
        )
        assert mock_audit.call_args.args == (conn,)
        assert mock_audit.call_args.kwargs["action"] == AuditAction.AGREEMENT_CREATED
        assert mock_audit.call_args.kwargs["request_id"] == "req-agr-1"
    else:
        assert resp.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        assert resp.json()["code"] == "forbidden"
        mock_audit.assert_not_called()


def test_post_agreement_enforces_csrf_origin_and_forbids_extra_fields() -> None:
    engine, _conn = _fake_engine()
    raw_token, csrf, sess, _org, mem = _session_fixtures(role=Role.OWNER)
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
        patch("app.modules.audit.service.record_event") as mock_audit,
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        body = {
            "brand_id": str(uuid.uuid4()),
            "creator_id": str(uuid.uuid4()),
            "title": "Deal",
        }

        bad_origin = client.post(
            "/api/v1/agreements",
            json=body,
            headers=_headers(origin="https://evil.example", csrf=csrf),
        )
        assert bad_origin.status_code == 403 and bad_origin.json()["code"] == "origin_not_allowed"

        bad_csrf = client.post(
            "/api/v1/agreements",
            json=body,
            headers=_headers(csrf="wrong-csrf"),
        )
        assert bad_csrf.status_code == 403 and bad_csrf.json()["code"] == "csrf_invalid"

        bad_org = client.post(
            "/api/v1/agreements",
            json={**body, "org_id": str(uuid.uuid4())},
            headers=_headers(csrf=csrf),
        )
        assert bad_org.status_code == 422
        assert bad_org.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
        mock_audit.assert_not_called()
