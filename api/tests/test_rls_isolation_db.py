import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.errors import InsufficientPrivilege
from sqlalchemy import Engine, QueuePool, create_engine, delete, insert, select, text, update
from sqlalchemy.exc import ProgrammingError

from app.core.db import create_db_engine, verify_runtime_role
from app.core.security import generate_opaque_token, hash_password, hash_token
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.identity import repository
from app.modules.identity.models import Invite, Membership, Organization, User

pytestmark = pytest.mark.postgres


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run PostgreSQL RLS isolation tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set to run PostgreSQL catalog/dispatch tests.")
    return url


def _app_engine() -> Engine:
    return create_db_engine(_app_url())


def _admin_engine() -> Engine:
    return create_db_engine(_admin_url())


def _insert_user(engine: Engine, label: str) -> uuid.UUID:
    uid = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            insert(User).values(
                id=uid,
                email=f"{label}.{uuid.uuid4().hex[:10]}@example.com",
                display_name=f"RLS {label}",
                password_hash=hash_password("StrongTestPass!123"),
            )
        )
    return uid


def _seed_org(engine: Engine, *, name: str, owner_id: uuid.UUID) -> uuid.UUID:
    org_id = uuid.uuid4()
    with tenant_begin(engine, org_id=org_id, user_id=owner_id) as conn:
        conn.execute(insert(Organization).values(id=org_id, name=name, created_by=owner_id))
        conn.execute(
            insert(Membership).values(
                id=uuid.uuid4(),
                org_id=org_id,
                user_id=owner_id,
                role="owner",
                created_by=owner_id,
            )
        )
    return org_id


def _cleanup(engine: Engine, *, org_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    for oid in org_ids:
        with tenant_begin(engine, org_id=oid) as conn:
            conn.execute(delete(Organization).where(Organization.id == oid))
    if user_ids:
        with engine.begin() as conn:
            conn.execute(delete(User).where(User.id.in_(user_ids)))


def test_catalog_rls_policies_and_dispatch_privileges() -> None:
    app_engine = _app_engine()
    admin_engine = _admin_engine()
    try:
        verify_runtime_role(app_engine)
        with admin_engine.connect() as conn:
            # M1-2: Every table with org_id plus organizations has ENABLE, FORCE, and >=1 policy.
            org_tables = {
                str(r)
                for r in conn.execute(
                    text(
                        "SELECT c.relname "
                        "FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') "
                        "AND ("
                        "  c.relname = 'organizations' "
                        "  OR EXISTS ("
                        "    SELECT 1 FROM pg_attribute a "
                        "    WHERE a.attrelid = c.oid "
                        "      AND a.attname = 'org_id' "
                        "      AND NOT a.attisdropped"
                        "  )"
                        ")"
                    )
                )
                .scalars()
                .all()
            }
            assert {"organizations", "memberships", "invites"}.issubset(org_tables)

            rls_rows = conn.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
                    "(SELECT COUNT(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policy_count "
                    "FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = ANY(:tables)"
                ),
                {"tables": sorted(org_tables)},
            ).all()
            for relname, enabled, forced, pol_count in rls_rows:
                assert enabled is True, f"{relname} missing ENABLE ROW LEVEL SECURITY"
                assert forced is True, f"{relname} missing FORCE ROW LEVEL SECURITY"
                assert int(pol_count) >= 1, f"{relname} has no RLS policy"

            # Exact policy inventory and role scoping.
            policies = {
                (str(t), str(n)): (str(cmd), tuple(sorted(str(r) for r in roles)))
                for t, n, cmd, roles in conn.execute(
                    text(
                        "SELECT tablename, policyname, cmd, roles "
                        "FROM pg_policies WHERE schemaname = 'public' "
                        "AND tablename IN ('organizations', 'memberships', 'invites')"
                    )
                ).all()
            }
            assert policies == {
                ("organizations", "tenant"): ("ALL", ("public",)),
                ("organizations", "user_member_select"): ("SELECT", ("licentra_app",)),
                ("organizations", "dispatch_select"): ("SELECT", ("licentra_dispatch",)),
                ("memberships", "tenant"): ("ALL", ("public",)),
                ("memberships", "user_self_select"): ("SELECT", ("public",)),
                ("invites", "tenant"): ("ALL", ("public",)),
                ("invites", "dispatch_select"): ("SELECT", ("licentra_dispatch",)),
            }

            # SECURITY DEFINER functions metadata.
            fn_rows = conn.execute(
                text(
                    "SELECT p.proname, pg_get_userbyid(p.proowner) AS owner_name, "
                    "p.prosecdef, p.proconfig "
                    "FROM pg_proc p "
                    "JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'public' "
                    "AND p.proname IN ('lookup_invite_by_token_hash', 'list_organization_ids')"
                )
            ).all()
            assert len(fn_rows) == 2
            for proname, owner_name, prosecdef, proconfig in fn_rows:
                assert owner_name == "licentra_dispatch", f"{proname} wrong owner"
                assert prosecdef is True, f"{proname} must be SECURITY DEFINER"
                assert proconfig is not None and any(
                    cfg == "search_path=pg_catalog, pg_temp" for cfg in proconfig
                ), f"{proname} unexpected proconfig={proconfig!r}"

            # Function ACLs: PUBLIC revoked, licentra_app only on invite lookup,
            # grantor = licentra_dispatch.
            acl_rows = conn.execute(
                text(
                    "SELECT p.proname, "
                    "COALESCE(grantee.rolname, 'PUBLIC') AS grantee_name, "
                    "grantor.rolname AS grantor_name, "
                    "acl.privilege_type "
                    "FROM pg_proc p "
                    "JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner)))"
                    " AS acl "
                    "LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee "
                    "JOIN pg_roles grantor ON grantor.oid = acl.grantor "
                    "WHERE n.nspname = 'public' "
                    "AND p.proname IN ('lookup_invite_by_token_hash', 'list_organization_ids')"
                )
            ).all()
            public_exec = [
                (p, g) for p, g, _gr, priv in acl_rows if g == "PUBLIC" and priv == "EXECUTE"
            ]
            assert public_exec == []
            app_exec = [
                (p, gr) for p, g, gr, priv in acl_rows if g == "licentra_app" and priv == "EXECUTE"
            ]
            assert app_exec == [("lookup_invite_by_token_hash", "licentra_dispatch")]

            assert (
                conn.execute(
                    text(
                        "SELECT has_function_privilege("
                        "'licentra_app', 'public.lookup_invite_by_token_hash(text)', 'EXECUTE')"
                    )
                ).scalar_one()
                is True
            )
            assert (
                conn.execute(
                    text(
                        "SELECT has_function_privilege("
                        "'licentra_app', 'public.list_organization_ids()', 'EXECUTE')"
                    )
                ).scalar_one()
                is False
            )

            # Dispatch least privilege: no CREATE on public, no memberships SELECT, no DML writes.
            assert (
                conn.execute(
                    text("SELECT has_schema_privilege('licentra_dispatch', 'public', 'CREATE')")
                ).scalar_one()
                is False
            )
            assert (
                conn.execute(
                    text(
                        "SELECT has_table_privilege("
                        "'licentra_dispatch', 'public.memberships', 'SELECT')"
                    )
                ).scalar_one()
                is False
            )
            for tbl in ("organizations", "invites"):
                privs = conn.execute(
                    text(
                        "SELECT "
                        "has_table_privilege("
                        "'licentra_dispatch', format('public.%I', CAST(:t AS text)), 'SELECT'), "
                        "has_table_privilege("
                        "'licentra_dispatch', format('public.%I', CAST(:t AS text)), 'INSERT'), "
                        "has_table_privilege("
                        "'licentra_dispatch', format('public.%I', CAST(:t AS text)), 'UPDATE'), "
                        "has_table_privilege("
                        "'licentra_dispatch', format('public.%I', CAST(:t AS text)), 'DELETE'), "
                        "has_table_privilege("
                        "'licentra_dispatch', format('public.%I', CAST(:t AS text)), 'TRUNCATE')"
                    ),
                    {"t": tbl},
                ).one()
                assert tuple(privs) == (True, False, False, False, False)

            # Temporary Option A grant must not linger after migrations.
            leftover = conn.execute(
                text(
                    "SELECT COUNT(*) FROM pg_auth_members m "
                    "JOIN pg_roles r ON r.oid = m.roleid "
                    "JOIN pg_roles mem ON mem.oid = m.member "
                    "WHERE r.rolname = 'licentra_dispatch' AND mem.rolname = 'licentra_owner'"
                )
            ).scalar_one()
            assert int(leftover) == 0
    finally:
        app_engine.dispose()
        admin_engine.dispose()


def test_dispatch_function_execution_and_invite_token_states() -> None:
    app_engine = _app_engine()
    admin_engine = _admin_engine()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    valid_tok = generate_opaque_token()
    used_tok = generate_opaque_token()
    expired_tok = generate_opaque_token()
    unknown_tok = generate_opaque_token()
    try:
        owner_id = _insert_user(app_engine, "dispowner")
        user_ids.append(owner_id)
        org_a = _seed_org(app_engine, name="Dispatch Org A", owner_id=owner_id)
        org_b = _seed_org(app_engine, name="Dispatch Org B", owner_id=owner_id)
        org_ids.extend([org_a, org_b])

        with tenant_begin(app_engine, org_id=org_a, user_id=owner_id) as conn:
            conn.execute(
                text(
                    "INSERT INTO public.invites "
                    "(id, org_id, token_hash, role, expires_at, used_at, created_by) VALUES "
                    "(:id1, :org_id, :h1, 'viewer', now() + interval '7 days', NULL, :uid), "
                    "(:id2, :org_id, :h2, 'viewer', now() + interval '7 days', now(), :uid), "
                    "(:id3, :org_id, :h3, 'viewer', now() - interval '1 minute', NULL, :uid)"
                ),
                {
                    "id1": uuid.uuid4(),
                    "id2": uuid.uuid4(),
                    "id3": uuid.uuid4(),
                    "org_id": org_a,
                    "h1": hash_token(valid_tok),
                    "h2": hash_token(used_tok),
                    "h3": hash_token(expired_tok),
                    "uid": owner_id,
                },
            )

        # licentra_dispatch executes list_organization_ids() without memberships SELECT privilege.
        with admin_engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(text("SET LOCAL ROLE licentra_dispatch"))
                listed = {
                    row[0]
                    for row in conn.execute(
                        text("SELECT org_id FROM public.list_organization_ids()")
                    ).all()
                }
                assert org_a in listed and org_b in listed
            finally:
                tx.rollback()

        # licentra_app is denied list_organization_ids().
        with pytest.raises(ProgrammingError) as exc_info:
            with app_engine.connect() as conn:
                conn.execute(text("SELECT org_id FROM public.list_organization_ids()"))
        assert isinstance(exc_info.value.orig, InsufficientPrivilege)

        # licentra_app invite lookup returns org_id only for valid unused unexpired invite.
        with app_engine.connect() as conn:
            assert (
                repository.lookup_invite_org_id_by_token_hash(
                    conn, token_hash=hash_token(valid_tok)
                )
                == org_a
            )
            assert (
                repository.lookup_invite_org_id_by_token_hash(conn, token_hash=hash_token(used_tok))
                is None
            )
            assert (
                repository.lookup_invite_org_id_by_token_hash(
                    conn, token_hash=hash_token(expired_tok)
                )
                is None
            )
            assert (
                repository.lookup_invite_org_id_by_token_hash(
                    conn, token_hash=hash_token(unknown_tok)
                )
                is None
            )
    finally:
        _cleanup(app_engine, org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_rls_missing_context_and_cross_tenant_isolation() -> None:
    app_engine = _app_engine()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        user_a = _insert_user(app_engine, "rlsa")
        user_b = _insert_user(app_engine, "rlsb")
        user_ids.extend([user_a, user_b])
        org_a = _seed_org(app_engine, name="RLS Org A", owner_id=user_a)
        org_b = _seed_org(app_engine, name="RLS Org B", owner_id=user_b)
        org_ids.extend([org_a, org_b])

        inv_a = uuid.uuid4()
        inv_b = uuid.uuid4()
        expires = datetime.now(UTC) + timedelta(days=7)
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            conn.execute(
                insert(Invite).values(
                    id=inv_a,
                    org_id=org_a,
                    token_hash=hash_token(generate_opaque_token()),
                    role="viewer",
                    expires_at=expires,
                    created_by=user_a,
                )
            )
        with tenant_begin(app_engine, org_id=org_b, user_id=user_b) as conn:
            conn.execute(
                insert(Invite).values(
                    id=inv_b,
                    org_id=org_b,
                    token_hash=hash_token(generate_opaque_token()),
                    role="viewer",
                    expires_at=expires,
                    created_by=user_b,
                )
            )

        # Missing context: reads return 0 rows and writes fail.
        with app_engine.connect() as conn:
            assert conn.execute(select(Organization.id)).all() == []
            assert conn.execute(select(Membership.id)).all() == []
            assert conn.execute(select(Invite.id)).all() == []

        for stmt in (
            insert(Organization).values(id=uuid.uuid4(), name="No Context Org"),
            insert(Membership).values(id=uuid.uuid4(), org_id=org_a, user_id=user_b, role="viewer"),
            insert(Invite).values(
                id=uuid.uuid4(),
                org_id=org_a,
                token_hash=hash_token(generate_opaque_token()),
                role="viewer",
                expires_at=expires,
            ),
        ):
            with pytest.raises(ProgrammingError) as exc_info:
                with app_engine.begin() as conn:
                    conn.execute(stmt)
            assert isinstance(exc_info.value.orig, InsufficientPrivilege)

        # Org A context cannot read, update, delete, or insert Org B rows.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert conn.execute(select(Organization.id)).scalars().all() == [org_a]
            assert conn.execute(select(Membership.org_id)).scalars().all() == [org_a]
            assert conn.execute(select(Invite.id)).scalars().all() == [inv_a]

            assert (
                conn.execute(
                    update(Organization).where(Organization.id == org_b).values(name="Hijacked")
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    update(Membership).where(Membership.org_id == org_b).values(role="viewer")
                ).rowcount
                == 0
            )
            assert (
                conn.execute(update(Invite).where(Invite.id == inv_b).values(role="owner")).rowcount
                == 0
            )
            assert conn.execute(delete(Invite).where(Invite.id == inv_b)).rowcount == 0
            assert conn.execute(delete(Membership).where(Membership.org_id == org_b)).rowcount == 0
            assert conn.execute(delete(Organization).where(Organization.id == org_b)).rowcount == 0

        for cross_stmt in (
            insert(Organization).values(id=uuid.uuid4(), name="Wrong Org"),
            insert(Membership).values(id=uuid.uuid4(), org_id=org_b, user_id=user_a, role="owner"),
            insert(Invite).values(
                id=uuid.uuid4(),
                org_id=org_b,
                token_hash=hash_token(generate_opaque_token()),
                role="viewer",
                expires_at=expires,
            ),
        ):
            with pytest.raises(ProgrammingError) as exc_cross:
                with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                    conn.execute(cross_stmt)
            assert isinstance(exc_cross.value.orig, InsufficientPrivilege)

        # Verify Org B rows remain intact.
        with tenant_connect(app_engine, org_id=org_b, user_id=user_b) as conn:
            assert (
                conn.execute(select(Organization.name).where(Organization.id == org_b)).scalar_one()
                == "RLS Org B"
            )
            assert conn.execute(select(Invite.id).where(Invite.id == inv_b)).scalar_one() == inv_b
    finally:
        _cleanup(app_engine, org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_rls_user_membership_discovery_without_active_org() -> None:
    app_engine = _app_engine()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        user_a = _insert_user(app_engine, "discovA")
        user_b = _insert_user(app_engine, "discovB")
        user_c = _insert_user(app_engine, "discovC")
        user_ids.extend([user_a, user_b, user_c])
        org_a = _seed_org(app_engine, name="Discov Org A", owner_id=user_a)
        org_b = _seed_org(app_engine, name="Discov Org B", owner_id=user_b)
        org_c = _seed_org(app_engine, name="Discov Org C", owner_id=user_c)
        org_ids.extend([org_a, org_b, org_c])

        # Add user_a as viewer in org_b.
        with tenant_begin(app_engine, org_id=org_b, user_id=user_b) as conn:
            conn.execute(
                insert(Membership).values(
                    id=uuid.uuid4(),
                    org_id=org_b,
                    user_id=user_a,
                    role="viewer",
                    created_by=user_b,
                )
            )

        with tenant_connect(app_engine, org_id=None, user_id=user_a) as conn:
            mem_rows = conn.execute(select(Membership.org_id, Membership.user_id)).all()
            assert {r[0] for r in mem_rows} == {org_a, org_b}
            assert {r[1] for r in mem_rows} == {user_a}
            assert {r for r in conn.execute(select(Organization.id)).scalars().all()} == {
                org_a,
                org_b,
            }

        with tenant_connect(app_engine, org_id=None, user_id=user_b) as conn:
            mem_rows_b = conn.execute(select(Membership.org_id, Membership.user_id)).all()
            assert mem_rows_b == [(org_b, user_b)]
            assert conn.execute(select(Organization.id)).scalars().all() == [org_b]

        # user_self_select is SELECT-only; user_a cannot insert self into org_c without org context.
        with pytest.raises(ProgrammingError) as exc_info:
            with tenant_begin(app_engine, org_id=None, user_id=user_a) as conn:
                conn.execute(
                    insert(Membership).values(
                        id=uuid.uuid4(),
                        org_id=org_c,
                        user_id=user_a,
                        role="owner",
                    )
                )
        assert isinstance(exc_info.value.orig, InsufficientPrivilege)
    finally:
        _cleanup(app_engine, org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_pool_size_one_context_resets_after_commit_rollback_and_exception() -> None:
    pool_engine = create_engine(_app_url(), poolclass=QueuePool, pool_size=1, max_overflow=0)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    pids: set[int] = set()

    def _assert_no_context() -> None:
        with pool_engine.connect() as conn:
            pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
            org_val = conn.execute(text("SELECT current_setting('app.org_id', true)")).scalar_one()
            user_val = conn.execute(
                text("SELECT current_setting('app.user_id', true)")
            ).scalar_one()
            assert org_val in (None, "")
            assert user_val in (None, "")
            assert conn.execute(select(Organization.id)).all() == []
            assert conn.execute(select(Membership.id)).all() == []
            assert conn.execute(select(Invite.id)).all() == []

    try:
        user_a = _insert_user(pool_engine, "poola")
        user_b = _insert_user(pool_engine, "poolb")
        user_ids.extend([user_a, user_b])
        org_a = _seed_org(pool_engine, name="Pool Org A", owner_id=user_a)
        org_b = _seed_org(pool_engine, name="Pool Org B", owner_id=user_b)
        org_ids.extend([org_a, org_b])

        # 1. After commit.
        with tenant_begin(pool_engine, org_id=org_a, user_id=user_a) as conn:
            pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
            assert conn.execute(select(Organization.id)).scalars().all() == [org_a]
        _assert_no_context()

        # 2. After explicit rollback (tenant_connect rolls back on exit).
        with tenant_connect(pool_engine, org_id=org_a, user_id=user_a) as conn:
            pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
            assert conn.execute(select(Organization.id)).scalars().all() == [org_a]
        _assert_no_context()

        # 3. After exception-triggered rollback.
        with pytest.raises(RuntimeError, match="forced"):
            with tenant_begin(pool_engine, org_id=org_a, user_id=user_a) as conn:
                pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
                assert conn.execute(select(Organization.id)).scalars().all() == [org_a]
                raise RuntimeError("forced")
        _assert_no_context()

        # 4. Reused connection properly accepts a new tenant context (Org B).
        with tenant_connect(pool_engine, org_id=org_b, user_id=user_b) as conn:
            pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
            assert conn.execute(
                text("SELECT current_setting('app.org_id', true)")
            ).scalar_one() == (str(org_b))
            assert conn.execute(
                text("SELECT current_setting('app.user_id', true)")
            ).scalar_one() == (str(user_b))
            assert conn.execute(select(Organization.id)).scalars().all() == [org_b]
        assert len(pids) == 1
    finally:
        _cleanup(pool_engine, org_ids=org_ids, user_ids=user_ids)
        pool_engine.dispose()
