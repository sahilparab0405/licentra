import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import Engine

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
from app.modules.identity.permissions import Action, Role
from app.modules.identity.repository import (
    ActiveSessionRecord,
    ConsumedInviteRecord,
    MemberDetailRecord,
    MembershipRecord,
    OrganizationRecord,
    UserMembershipRecord,
    UserRecord,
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


def _fake_engine() -> MagicMock:
    engine = MagicMock(spec=Engine)
    fake_conn = MagicMock()

    @contextmanager
    def _cm():  # type: ignore[no-untyped-def]
        yield fake_conn

    engine.begin.side_effect = _cm
    engine.connect.side_effect = _cm
    return engine


def _headers(*, origin: str | None = _ORIGIN, csrf: str | None = None) -> dict[str, str]:
    headers = {"X-Proxy-Secret": _PROXY_SECRET, "X-Client-IP": "198.51.100.10"}
    if origin is not None:
        headers["Origin"] = origin
    if csrf is not None:
        headers[CSRF_HEADER_NAME] = csrf
    return headers


def _session_fixtures(
    *,
    role: Role = Role.OWNER,
    is_demo: bool = False,
) -> tuple[str, str, ActiveSessionRecord, OrganizationRecord, UserMembershipRecord]:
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
    return raw_token, csrf, sess, org, mem


def test_no_duplicate_or_conflicting_identity_routes() -> None:
    app = create_app(
        settings=_make_settings(),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    pairs: list[tuple[str, str]] = []
    for path, path_item in app.openapi()["paths"].items():
        if path.startswith("/api/v1/"):
            for method in sorted(path_item.keys()):
                pairs.append((method.upper(), path))

    assert len(pairs) == len(set(pairs))
    expected = {
        ("POST", "/api/v1/auth/register"),
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/logout"),
        ("GET", "/api/v1/auth/me"),
        ("POST", "/api/v1/auth/switch-org"),
        ("GET", "/api/v1/members"),
        ("POST", "/api/v1/members"),
        ("PATCH", "/api/v1/members/{membership_id}"),
        ("POST", "/api/v1/invites"),
        ("POST", "/api/v1/invites/accept"),
    }
    assert expected.issubset(set(pairs))
    assert {("GET", "/api/v1/healthz"), ("GET", "/api/v1/readyz")}.issubset(set(pairs))


def test_switch_org_members_and_invites_happy_paths() -> None:
    raw_token, csrf, sess, org, mem = _session_fixtures(role=Role.OWNER)
    other_org = OrganizationRecord(
        id=uuid.uuid4(), name="Second", timezone="UTC", is_demo=False, expires_at=None
    )
    other_mem = UserMembershipRecord(
        membership_id=uuid.uuid4(),
        org_id=other_org.id,
        org_name="Second",
        org_timezone="UTC",
        org_is_demo=False,
        org_expires_at=None,
        role=Role.VIEWER.value,
        created_at=datetime.now(UTC),
    )
    bob_id = uuid.uuid4()
    bob_user = UserRecord(
        id=bob_id,
        email="bob@example.com",
        display_name="Bob",
        password_hash="$argon2id$hash",
        is_active=True,
    )
    member_row = MemberDetailRecord(
        id=mem.membership_id,
        user_id=sess.user_id,
        email="alice@example.com",
        display_name="Alice",
        role=Role.OWNER.value,
        created_at=mem.created_at,
    )
    app = create_app(
        settings=_make_settings(),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch(
            "app.modules.identity.repository.list_user_memberships",
            return_value=[mem, other_mem],
        ),
        patch(
            "app.modules.identity.repository.get_user_membership_in_org",
            return_value=other_mem,
        ),
        patch("app.modules.identity.repository.update_session_active_org"),
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        sw = client.post(
            "/api/v1/auth/switch-org",
            headers=_headers(csrf=csrf),
            json={"org_id": str(other_org.id)},
        )
        assert sw.status_code == 200
        assert sw.json()["active_org_id"] == str(other_org.id)
        assert sw.json()["active_role"] == "viewer"
        assert sw.json()["capabilities"] == [Action.RUN_CHECKS.value]

    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        patch("app.modules.identity.repository.get_organization_for_update", return_value=org),
        patch("app.modules.identity.repository.list_org_members", return_value=[member_row]),
        patch("app.modules.identity.repository.get_user_by_email", return_value=bob_user),
        patch("app.modules.identity.repository.create_membership"),
        patch("app.modules.identity.repository.create_invite"),
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        # GET /api/v1/members
        lst = client.get("/api/v1/members", headers=_headers(origin=None))
        assert lst.status_code == 200
        assert len(lst.json()) == 1
        assert lst.json()[0]["role"] == "owner"

        # POST /api/v1/members -> 201 (and extra org_id forbidden)
        def _fake_create_mem(_conn: object, **kwargs: object) -> None:
            added_id.append(kwargs["membership_id"])  # type: ignore[arg-type]

        added_id: list[uuid.UUID] = []

        def _fake_list_members(_conn: object, _org_id: object) -> list[MemberDetailRecord]:
            return [
                MemberDetailRecord(
                    id=added_id[-1],
                    user_id=bob_id,
                    email="bob@example.com",
                    display_name="Bob",
                    role="manager",
                    created_at=mem.created_at,
                )
            ]

        with (
            patch(
                "app.modules.identity.repository.create_membership",
                side_effect=_fake_create_mem,
            ),
            patch(
                "app.modules.identity.repository.list_org_members",
                side_effect=_fake_list_members,
            ),
        ):
            ok_add = client.post(
                "/api/v1/members",
                headers=_headers(csrf=csrf),
                json={"email": "bob@example.com", "role": "manager"},
            )
        assert ok_add.status_code == 201
        assert ok_add.json()["email"] == "bob@example.com"
        assert ok_add.json()["role"] == "manager"

        bad_add = client.post(
            "/api/v1/members",
            headers=_headers(csrf=csrf),
            json={"email": "bob@example.com", "role": "manager", "org_id": str(other_org.id)},
        )
        assert bad_add.status_code == 422
        assert bad_add.json()["code"] == "validation_error"

        # POST /api/v1/invites -> 201
        inv = client.post(
            "/api/v1/invites",
            headers=_headers(csrf=csrf),
            json={"role": "manager"},
        )
        assert inv.status_code == 201
        inv_body = inv.json()
        assert inv_body["org_id"] == str(org.id)
        assert "token" in inv_body and "token_hash" not in inv_body

        # PATCH /api/v1/members/{id} -> 200
        target_id = uuid.uuid4()
        target_mem = MembershipRecord(
            id=target_id,
            org_id=org.id,
            user_id=bob_id,
            role="viewer",
            created_at=mem.created_at,
        )
        updated_row = MemberDetailRecord(
            id=target_id,
            user_id=bob_id,
            email="bob@example.com",
            display_name="Bob",
            role="admin",
            created_at=mem.created_at,
        )
        with (
            patch(
                "app.modules.identity.repository.get_membership_by_id_in_org",
                return_value=target_mem,
            ),
            patch("app.modules.identity.repository.update_membership_role", return_value=1),
            patch("app.modules.identity.repository.list_org_members", return_value=[updated_row]),
        ):
            upd = client.patch(
                f"/api/v1/members/{target_id}",
                headers=_headers(csrf=csrf),
                json={"role": "admin"},
            )
        assert upd.status_code == 200
        assert upd.json()["role"] == "admin"

        # POST /api/v1/invites/accept -> 200
        consumed = ConsumedInviteRecord(id=uuid.uuid4(), org_id=other_org.id, role="manager")
        with (
            patch(
                "app.modules.identity.repository.lookup_invite_org_id_by_token_hash",
                return_value=other_org.id,
            ),
            patch(
                "app.modules.identity.repository.consume_invite_atomically",
                return_value=consumed,
            ),
            patch(
                "app.modules.identity.repository.get_organization_for_update",
                return_value=other_org,
            ),
            patch("app.modules.identity.repository.get_user_membership_in_org", return_value=None),
            patch("app.modules.identity.repository.update_session_active_org"),
            patch(
                "app.modules.identity.repository.list_user_memberships",
                return_value=[mem, other_mem],
            ),
        ):
            acc = client.post(
                "/api/v1/invites/accept",
                headers=_headers(csrf=csrf),
                json={"token": inv_body["token"]},
            )
        assert acc.status_code == 200
        assert acc.json()["active_org_id"] == str(other_org.id)


def test_routes_enforce_csrf_origin_proxy_and_problem_json() -> None:
    raw_token, csrf, sess, _org, mem = _session_fixtures(role=Role.VIEWER)
    app = create_app(
        settings=_make_settings(),
        engine=_fake_engine(),
        startup_check=lambda _eng: None,
    )
    with (
        patch(
            "app.modules.identity.repository.get_active_session_by_token_hash",
            return_value=sess,
        ),
        patch("app.modules.identity.repository.list_user_memberships", return_value=[mem]),
        patch("app.modules.identity.repository.get_user_membership_in_org", return_value=mem),
        TestClient(app, base_url=_ORIGIN) as client,
    ):
        client.cookies.set(SESSION_COOKIE_NAME, raw_token)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)

        # Missing CSRF rejected on all new write routes.
        for method, path, body in (
            ("POST", "/api/v1/auth/switch-org", {"org_id": str(uuid.uuid4())}),
            ("POST", "/api/v1/members", {"email": "bob@example.com", "role": "viewer"}),
            ("PATCH", f"/api/v1/members/{uuid.uuid4()}", {"role": "admin"}),
            ("POST", "/api/v1/invites", {"role": "viewer"}),
            ("POST", "/api/v1/invites/accept", {"token": "x" * 32}),
        ):
            res = client.request(method, path, headers=_headers(), json=body)
            assert res.status_code == 403
            assert res.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)
            assert res.json()["code"] == "csrf_invalid"

        # Viewer allowed GET /members, denied POST /members and POST /invites.
        with patch("app.modules.identity.repository.list_org_members", return_value=[]):
            viewer_list = client.get("/api/v1/members", headers=_headers(origin=None))
        assert viewer_list.status_code == 200
        assert viewer_list.json() == []
        denied_add = client.post(
            "/api/v1/members",
            headers=_headers(csrf=csrf),
            json={"email": "bob@example.com", "role": "viewer"},
        )
        assert denied_add.status_code == 403
        assert denied_add.json()["code"] == "forbidden"
        denied_inv = client.post(
            "/api/v1/invites",
            headers=_headers(csrf=csrf),
            json={"role": "viewer"},
        )
        assert denied_inv.status_code == 403
        assert denied_inv.json()["code"] == "forbidden"
