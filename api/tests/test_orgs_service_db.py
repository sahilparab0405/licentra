import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, insert, select

from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.errors import ProblemError
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    hash_token,
)
from app.core.tenancy import tenant_begin, tenant_connect
from app.main import create_app
from app.modules.identity import repository, service
from app.modules.identity.models import Invite, Membership, Organization, Session, User
from app.modules.identity.permissions import Role

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run PostgreSQL org service tests.")
    return url


def _make_settings() -> Settings:
    return Settings(
        database_url=_app_url(),  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


def _headers(csrf: str | None = None) -> dict[str, str]:
    headers = {
        "Origin": _ORIGIN,
        "X-Proxy-Secret": _PROXY_SECRET,
        "X-Client-IP": f"198.51.100.{uuid.uuid4().int % 200 + 10}",
    }
    if csrf is not None:
        headers[CSRF_HEADER_NAME] = csrf
    return headers


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail(
            "TEST_ADMIN_DATABASE_URL must be set to verify RLS-independent rollback counts."
        )
    return url


def _cleanup(
    engine: Engine,
    *,
    org_ids: list[uuid.UUID],
    user_ids: list[uuid.UUID],
) -> None:
    for oid in org_ids:
        with tenant_begin(engine, org_id=oid) as conn:
            conn.execute(delete(Organization).where(Organization.id == oid))
    if user_ids:
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id.in_(user_ids)))


@pytest.mark.parametrize(
    "fail_step", ["create_organization", "create_membership", "create_session"]
)
def test_register_rolls_back_atomically_on_partial_failure(fail_step: str) -> None:
    engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    email = f"rollback.{uuid.uuid4().hex[:10]}@example.com"
    try:
        # Use admin connection solely for cross-tenant rollback row-count verification.
        with admin_engine.connect() as conn:
            before_users = conn.execute(select(func.count(User.id))).scalar_one()
            before_orgs = conn.execute(select(func.count(Organization.id))).scalar_one()
            before_memberships = conn.execute(select(func.count(Membership.id))).scalar_one()
            before_sessions = conn.execute(select(func.count(Session.id))).scalar_one()

        with (
            patch(
                f"app.modules.identity.repository.{fail_step}",
                side_effect=RuntimeError(f"boom in {fail_step}"),
            ),
            pytest.raises(RuntimeError, match=fail_step),
        ):
            service.register_user(
                engine,
                settings,
                email=email,
                display_name="Rollback User",
                password=_PW,
            )

        with admin_engine.connect() as conn:
            assert (
                conn.execute(select(func.count(User.id)).where(User.email == email)).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    select(func.count(Organization.id)).where(
                        Organization.name == "Rollback User's workspace"
                    )
                ).scalar_one()
                == 0
            )
            assert conn.execute(select(func.count(User.id))).scalar_one() == before_users
            assert conn.execute(select(func.count(Organization.id))).scalar_one() == before_orgs
            assert (
                conn.execute(select(func.count(Membership.id))).scalar_one() == before_memberships
            )
            assert conn.execute(select(func.count(Session.id))).scalar_one() == before_sessions
    finally:
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.email == email))
        engine.dispose()
        admin_engine.dispose()


def test_concurrent_last_owner_demotion_serializes_with_org_lock() -> None:
    engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        owner_a = service.register_user(
            engine,
            settings,
            email=f"ownera.{uuid.uuid4().hex[:8]}@example.com",
            display_name="Owner A",
            password=_PW,
        )
        owner_b = service.register_user(
            engine,
            settings,
            email=f"ownerb.{uuid.uuid4().hex[:8]}@example.com",
            display_name="Owner B",
            password=_PW,
        )
        org_a_id = owner_a.body.active_org_id
        assert org_a_id is not None
        org_b_id = owner_b.body.active_org_id
        assert org_b_id is not None
        org_ids.extend([org_a_id, org_b_id])
        user_ids.extend([owner_a.body.user.id, owner_b.body.user.id])

        sess_a = service.get_authenticated_session(engine, settings, owner_a.raw_session_token)
        ctx_a = service.resolve_active_org_context(engine, sess_a)

        # Make Owner B a second owner of org A.
        added_b = service.add_member(engine, ctx_a, email=owner_b.body.user.email, role=Role.OWNER)
        members_a = service.list_members(engine, ctx_a)
        mem_a_id = next(m.id for m in members_a if m.user_id == owner_a.body.user.id)

        sess_b = service.switch_active_org(
            engine,
            service.get_authenticated_session(engine, settings, owner_b.raw_session_token),
            org_id=org_a_id,
        )
        ctx_b = service.resolve_active_org_context(engine, sess_b)

        barrier = threading.Barrier(2)
        real_lock = repository.get_organization_for_update

        def synchronized_lock(
            conn: object, org_id: uuid.UUID
        ) -> repository.OrganizationRecord | None:
            barrier.wait(timeout=10)
            return real_lock(conn, org_id)  # type: ignore[arg-type]

        def attempt_demote(ctx: service.ActiveOrgContext, target_mem_id: uuid.UUID) -> str:
            try:
                service.update_member_role(
                    engine,
                    ctx,
                    membership_id=target_mem_id,
                    new_role=Role.ADMIN,
                )
                return "ok"
            except ProblemError as exc:
                return f"{exc.status_code}:{exc.code}"

        with (
            patch(
                "app.modules.identity.repository.get_organization_for_update",
                side_effect=synchronized_lock,
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            f1 = pool.submit(attempt_demote, ctx_a, mem_a_id)
            f2 = pool.submit(attempt_demote, ctx_b, added_b.id)
            outcomes = sorted([f1.result(), f2.result()])

        assert outcomes == ["409:last_owner", "ok"]
        with tenant_connect(engine, org_id=org_a_id) as conn:
            remaining_owners = repository.count_org_owners(conn, org_a_id)
            assert remaining_owners == 1
    finally:
        _cleanup(engine, org_ids=org_ids, user_ids=user_ids)
        engine.dispose()


def test_concurrent_invite_acceptance_allows_only_one_consumer() -> None:
    engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        owner = service.register_user(
            engine,
            settings,
            email=f"invowner.{uuid.uuid4().hex[:8]}@example.com",
            display_name="Owner",
            password=_PW,
        )
        u1 = service.register_user(
            engine,
            settings,
            email=f"invu1.{uuid.uuid4().hex[:8]}@example.com",
            display_name="User One",
            password=_PW,
        )
        u2 = service.register_user(
            engine,
            settings,
            email=f"invu2.{uuid.uuid4().hex[:8]}@example.com",
            display_name="User Two",
            password=_PW,
        )
        assert owner.body.active_org_id is not None
        assert u1.body.active_org_id is not None
        assert u2.body.active_org_id is not None
        org_a_id = owner.body.active_org_id
        org_ids.extend([org_a_id, u1.body.active_org_id, u2.body.active_org_id])
        user_ids.extend([owner.body.user.id, u1.body.user.id, u2.body.user.id])

        owner_ctx = service.resolve_active_org_context(
            engine,
            service.get_authenticated_session(engine, settings, owner.raw_session_token),
        )
        invite = service.create_invite(engine, owner_ctx, role=Role.MANAGER)
        s1 = service.get_authenticated_session(engine, settings, u1.raw_session_token)
        s2 = service.get_authenticated_session(engine, settings, u2.raw_session_token)

        barrier = threading.Barrier(2)
        real_consume = repository.consume_invite_atomically

        def synchronized_consume(
            conn: object,
            *,
            token_hash: str,
            now: datetime,
        ) -> repository.ConsumedInviteRecord | None:
            barrier.wait(timeout=10)
            return real_consume(conn, token_hash=token_hash, now=now)  # type: ignore[arg-type]

        def attempt_accept(sess: service.AuthenticatedSession) -> str:
            try:
                service.accept_invite(engine, sess, token=invite.token)
                return "ok"
            except ProblemError as exc:
                return f"{exc.status_code}:{exc.code}"

        with (
            patch(
                "app.modules.identity.repository.consume_invite_atomically",
                side_effect=synchronized_consume,
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            f1 = pool.submit(attempt_accept, s1)
            f2 = pool.submit(attempt_accept, s2)
            outcomes = sorted([f1.result(), f2.result()])

        assert outcomes == ["404:invite_invalid", "ok"]
        with tenant_connect(engine, org_id=org_a_id) as conn:
            used_at = conn.execute(
                select(Invite.used_at).where(Invite.id == invite.id)
            ).scalar_one()
            assert used_at is not None
            member_count = conn.execute(
                select(func.count(Membership.id)).where(Membership.org_id == org_a_id)
            ).scalar_one()
            assert member_count == 2  # owner + exactly 1 accepted invitee
    finally:
        _cleanup(engine, org_ids=org_ids, user_ids=user_ids)
        engine.dispose()


def test_invite_acceptance_rolls_back_used_at_on_duplicate_and_demo_org() -> None:
    engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    now = datetime.now(UTC)
    try:
        owner = service.register_user(
            engine,
            settings,
            email=f"rbowner.{uuid.uuid4().hex[:8]}@example.com",
            display_name="Owner",
            password=_PW,
        )
        assert owner.body.active_org_id is not None
        org_id = owner.body.active_org_id
        org_ids.append(org_id)
        user_ids.append(owner.body.user.id)

        owner_sess = service.get_authenticated_session(engine, settings, owner.raw_session_token)
        owner_ctx = service.resolve_active_org_context(engine, owner_sess)
        invite = service.create_invite(engine, owner_ctx, role=Role.VIEWER, now=now)

        # Already-a-member owner rejects with 409 and rolls back used_at to NULL.
        with pytest.raises(ProblemError) as exc_dup:
            service.accept_invite(engine, owner_sess, token=invite.token, now=now)
        assert exc_dup.value.status_code == 409
        assert exc_dup.value.code == "already_a_member"
        with tenant_connect(engine, org_id=org_id) as conn:
            used_after_dup = conn.execute(
                select(Invite.used_at).where(Invite.id == invite.id)
            ).scalar_one()
            assert used_after_dup is None

        # Demo org invite inserted directly -> acceptance rejects 403 and rolls back used_at.
        demo_org_id = uuid.uuid4()
        demo_inv_id = uuid.uuid4()
        demo_raw_token = f"demo-token-{uuid.uuid4().hex}"
        org_ids.append(demo_org_id)
        with tenant_begin(engine, org_id=demo_org_id) as conn:
            conn.execute(
                insert(Organization).values(
                    id=demo_org_id,
                    name="Demo Org",
                    is_demo=True,
                    expires_at=now + timedelta(hours=24),
                )
            )
            conn.execute(
                insert(Invite).values(
                    id=demo_inv_id,
                    org_id=demo_org_id,
                    token_hash=hash_token(demo_raw_token),
                    role=Role.VIEWER.value,
                    expires_at=now + timedelta(days=7),
                )
            )

        with pytest.raises(ProblemError) as exc_demo:
            service.accept_invite(engine, owner_sess, token=demo_raw_token, now=now)
        assert exc_demo.value.status_code == 403
        assert exc_demo.value.code == "forbidden"
        with tenant_connect(engine, org_id=demo_org_id) as conn:
            used_after_demo = conn.execute(
                select(Invite.used_at).where(Invite.id == demo_inv_id)
            ).scalar_one()
            assert used_after_demo is None
            demo_mem_count = conn.execute(
                select(func.count(Membership.id)).where(Membership.org_id == demo_org_id)
            ).scalar_one()
            assert demo_mem_count == 0
        with engine.connect() as conn:
            sess_org = conn.execute(
                select(Session.active_org_id).where(Session.id == owner_sess.session_id)
            ).scalar_one()
            assert sess_org == org_id
    finally:
        _cleanup(engine, org_ids=org_ids, user_ids=user_ids)
        engine.dispose()


def test_http_org_switching_and_cross_org_isolation_on_postgres() -> None:
    engine = create_db_engine(_app_url())
    settings = _make_settings()
    app = create_app(settings=settings, engine=engine, startup_check=lambda _eng: None)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        with (
            TestClient(app, base_url=_ORIGIN) as alice,
            TestClient(app, base_url=_ORIGIN) as bob,
        ):
            reg_a = alice.post(
                "/api/v1/auth/register",
                headers=_headers(),
                json={
                    "email": f"isoa.{uuid.uuid4().hex[:8]}@example.com",
                    "display_name": "Alice",
                    "password": _PW,
                },
            )
            assert reg_a.status_code == 201
            org_a = uuid.UUID(reg_a.json()["active_org_id"])
            user_a = uuid.UUID(reg_a.json()["user"]["id"])
            csrf_a = alice.cookies.get(CSRF_COOKIE_NAME)
            assert csrf_a is not None
            org_ids.append(org_a)
            user_ids.append(user_a)

            reg_b = bob.post(
                "/api/v1/auth/register",
                headers=_headers(),
                json={
                    "email": f"isob.{uuid.uuid4().hex[:8]}@example.com",
                    "display_name": "Bob",
                    "password": _PW,
                },
            )
            assert reg_b.status_code == 201
            org_b = uuid.UUID(reg_b.json()["active_org_id"])
            user_b = uuid.UUID(reg_b.json()["user"]["id"])
            csrf_b = bob.cookies.get(CSRF_COOKIE_NAME)
            assert csrf_b is not None
            org_ids.append(org_b)
            user_ids.append(user_b)

            # Alice cannot switch into Bob's org or mutate Bob's membership.
            bad_switch = alice.post(
                "/api/v1/auth/switch-org",
                headers=_headers(csrf=csrf_a),
                json={"org_id": str(org_b)},
            )
            assert bad_switch.status_code == 404
            assert bad_switch.json()["code"] == "organization_not_found"

            bob_members = bob.get("/api/v1/members", headers=_headers())
            assert bob_members.status_code == 200
            bob_mem_id = bob_members.json()[0]["id"]

            cross_patch = alice.patch(
                f"/api/v1/members/{bob_mem_id}",
                headers=_headers(csrf=csrf_a),
                json={"role": "viewer"},
            )
            assert cross_patch.status_code == 404
            assert cross_patch.json()["code"] == "membership_not_found"

            # Alice invites Bob; Bob accepts -> active_org_id switches to org_a; Bob switches back.
            inv = alice.post(
                "/api/v1/invites",
                headers=_headers(csrf=csrf_a),
                json={"role": "manager"},
            )
            assert inv.status_code == 201
            acc = bob.post(
                "/api/v1/invites/accept",
                headers=_headers(csrf=csrf_b),
                json={"token": inv.json()["token"]},
            )
            assert acc.status_code == 200
            assert acc.json()["active_org_id"] == str(org_a)
            assert acc.json()["active_role"] == "manager"

            sw_back = bob.post(
                "/api/v1/auth/switch-org",
                headers=_headers(csrf=csrf_b),
                json={"org_id": str(org_b)},
            )
            assert sw_back.status_code == 200
            assert sw_back.json()["active_org_id"] == str(org_b)
            assert sw_back.json()["active_role"] == "owner"

            # Verify DB session reflects switch and Bob's membership in org_b remained owner.
            with engine.connect() as conn:
                bob_sess_org = conn.execute(
                    select(Session.active_org_id).where(Session.user_id == user_b)
                ).scalar_one()
                assert bob_sess_org == org_b
            with tenant_connect(engine, org_id=org_b, user_id=user_b) as conn:
                bob_role = conn.execute(
                    select(Membership.role).where(Membership.id == uuid.UUID(bob_mem_id))
                ).scalar_one()
                assert bob_role == "owner"
    finally:
        _cleanup(engine, org_ids=org_ids, user_ids=user_ids)
        engine.dispose()
