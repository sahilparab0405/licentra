import importlib.util
import uuid
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Connection

from app.modules.identity import repository

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0003_rls_and_dispatch_functions.py"
)


def _load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0003", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_bind(
    *,
    current_role: str = "licentra_owner",
    role_exists: bool = True,
    can_set: bool = True,
) -> MagicMock:
    bind = MagicMock()
    first_result = MagicMock()
    first_result.one.return_value = (current_role, role_exists)
    second_result = MagicMock()
    second_result.scalar_one.return_value = can_set
    bind.execute.side_effect = [first_result, second_result]
    return bind


def test_lookup_invite_org_id_by_token_hash_uses_parameterized_function_call() -> None:
    expected_org_id = uuid.uuid4()
    token_hash = "a" * 64
    conn = MagicMock(spec=Connection)
    result = MagicMock()
    result.scalar_one_or_none.return_value = expected_org_id
    conn.execute.return_value = result

    found = repository.lookup_invite_org_id_by_token_hash(conn, token_hash=token_hash)

    assert found == expected_org_id
    stmt, params = conn.execute.call_args.args
    sql = str(stmt)
    assert sql == "SELECT org_id FROM public.lookup_invite_by_token_hash(:token_hash)"
    assert token_hash not in sql
    assert params == {"token_hash": token_hash}


def test_lookup_invite_org_id_by_token_hash_handles_string_uuid_and_none() -> None:
    expected_org_id = uuid.uuid4()
    conn = MagicMock(spec=Connection)

    result_str = MagicMock()
    result_str.scalar_one_or_none.return_value = str(expected_org_id)
    conn.execute.return_value = result_str
    assert repository.lookup_invite_org_id_by_token_hash(conn, token_hash="b" * 64) == (
        expected_org_id
    )

    result_none = MagicMock()
    result_none.scalar_one_or_none.return_value = None
    conn.execute.return_value = result_none
    assert repository.lookup_invite_org_id_by_token_hash(conn, token_hash="c" * 64) is None


def test_migration_0003_revision_metadata() -> None:
    mig = _load_migration()
    assert mig.revision == "0003_rls_and_dispatch_functions"
    assert mig.down_revision == "0002_orgs_memberships_invites"


@pytest.mark.parametrize(
    ("current_role", "role_exists", "can_set", "match"),
    [
        ("licentra_app", True, True, "licentra_owner"),
        ("licentra_owner", False, False, "must exist"),
        ("licentra_owner", True, False, "temporary SET membership"),
    ],
)
def test_migration_0003_precondition_rejects_unsafe_role_state(
    monkeypatch: pytest.MonkeyPatch,
    current_role: str,
    role_exists: bool,
    can_set: bool,
    match: str,
) -> None:
    mig = _load_migration()
    bind = _make_bind(current_role=current_role, role_exists=role_exists, can_set=can_set)
    executed: list[str] = []
    monkeypatch.setattr(mig.op, "get_bind", lambda: bind)
    monkeypatch.setattr(mig.op, "execute", executed.append)

    with pytest.raises(RuntimeError, match=match):
        mig.upgrade()
    assert executed == []

    bind_down = _make_bind(current_role=current_role, role_exists=role_exists, can_set=can_set)
    monkeypatch.setattr(mig.op, "get_bind", lambda: bind_down)
    with pytest.raises(RuntimeError, match=match):
        mig.downgrade()
    assert executed == []


def test_migration_0003_upgrade_enforces_rls_and_dispatch_least_privilege(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mig = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(mig.op, "get_bind", _make_bind)
    monkeypatch.setattr(mig.op, "execute", executed.append)

    mig.upgrade()

    # Dispatch receives only USAGE on public and SELECT on organizations/invites.
    assert "GRANT USAGE ON SCHEMA public TO licentra_dispatch" in executed
    assert (
        "GRANT SELECT ON TABLE public.organizations, public.invites TO licentra_dispatch"
        in executed
    )
    allowed_dispatch_grants = {
        "GRANT USAGE ON SCHEMA public TO licentra_dispatch",
        "GRANT SELECT ON TABLE public.organizations, public.invites TO licentra_dispatch",
        "GRANT CREATE ON SCHEMA public TO licentra_dispatch",
    }
    for stmt in executed:
        assert "INSERT, UPDATE, DELETE" not in stmt
        if stmt.startswith("GRANT ") and stmt.endswith("TO licentra_dispatch"):
            assert stmt in allowed_dispatch_grants
        elif "TO licentra_dispatch" in stmt:
            assert stmt.startswith("CREATE POLICY dispatch_select ")

    # All three tables have ENABLE and FORCE RLS.
    for table in ("organizations", "memberships", "invites"):
        assert f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY" in executed
        assert f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY" in executed

    # Exactly seven policies with transaction-local context expressions.
    policies = [stmt for stmt in executed if stmt.startswith("CREATE POLICY ")]
    assert len(policies) == 7
    org_expr = "NULLIF(current_setting('app.org_id', true), '')::uuid"
    user_expr = "NULLIF(current_setting('app.user_id', true), '')::uuid"
    assert any(
        "CREATE POLICY tenant ON public.organizations FOR ALL " in p
        and f"USING (id = {org_expr})" in p
        and f"WITH CHECK (id = {org_expr})" in p
        for p in policies
    )
    assert any(
        "CREATE POLICY user_member_select ON public.organizations FOR SELECT TO licentra_app " in p
        and f"m.user_id = {user_expr}" in p
        and "FROM public.memberships" in p
        for p in policies
    )
    assert any(
        "CREATE POLICY dispatch_select ON public.organizations FOR SELECT TO licentra_dispatch" in p
        for p in policies
    )
    assert any(
        "CREATE POLICY tenant ON public.memberships FOR ALL " in p
        and f"USING (org_id = {org_expr})" in p
        and f"WITH CHECK (org_id = {org_expr})" in p
        for p in policies
    )
    assert any(
        "CREATE POLICY user_self_select ON public.memberships FOR SELECT " in p
        and f"USING (user_id = {user_expr})" in p
        for p in policies
    )
    assert any(
        "CREATE POLICY tenant ON public.invites FOR ALL " in p
        and f"USING (org_id = {org_expr})" in p
        and f"WITH CHECK (org_id = {org_expr})" in p
        for p in policies
    )
    assert any(
        "CREATE POLICY dispatch_select ON public.invites FOR SELECT TO licentra_dispatch" in p
        for p in policies
    )

    # Functions are created directly as licentra_dispatch with temporary CREATE on public.
    idx_grant_create = executed.index("GRANT CREATE ON SCHEMA public TO licentra_dispatch")
    idx_set_role = executed.index("SET LOCAL ROLE licentra_dispatch")
    idx_reset_role = executed.index("RESET ROLE")
    idx_revoke_create = executed.index("REVOKE CREATE ON SCHEMA public FROM licentra_dispatch")
    assert idx_grant_create < idx_set_role < idx_reset_role < idx_revoke_create

    lookup_fn = next(
        s for s in executed if "CREATE FUNCTION public.lookup_invite_by_token_hash" in s
    )
    list_fn = next(s for s in executed if "CREATE FUNCTION public.list_organization_ids" in s)
    idx_lookup = executed.index(lookup_fn)
    idx_list = executed.index(list_fn)
    assert idx_set_role < idx_lookup < idx_reset_role
    assert idx_set_role < idx_list < idx_reset_role

    for fn_sql in (lookup_fn, list_fn):
        assert "SECURITY DEFINER" in fn_sql
        assert "SET search_path = pg_catalog, pg_temp" in fn_sql
        assert "RETURNS TABLE(org_id uuid)" in fn_sql
        assert "EXECUTE " not in fn_sql
    assert "FROM public.invites AS i" in lookup_fn
    assert "i.token_hash = p_token_hash" in lookup_fn
    assert "i.used_at IS NULL" in lookup_fn
    assert "i.expires_at > pg_catalog.now()" in lookup_fn
    assert "FROM public.organizations AS o" in list_fn

    # PUBLIC revoked on both; licentra_app granted EXECUTE on invite lookup only.
    assert "REVOKE ALL ON FUNCTION public.lookup_invite_by_token_hash(text) FROM PUBLIC" in executed
    assert "REVOKE ALL ON FUNCTION public.list_organization_ids() FROM PUBLIC" in executed
    assert (
        "GRANT EXECUTE ON FUNCTION public.lookup_invite_by_token_hash(text) TO licentra_app"
        in executed
    )
    assert not any("list_organization_ids" in s and "GRANT EXECUTE" in s for s in executed)


def test_migration_0003_downgrade_reverses_functions_policies_rls_and_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mig = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(mig.op, "get_bind", _make_bind)
    monkeypatch.setattr(mig.op, "execute", executed.append)

    mig.downgrade()

    idx_set = executed.index("SET LOCAL ROLE licentra_dispatch")
    idx_revoke_app = executed.index(
        "REVOKE EXECUTE ON FUNCTION public.lookup_invite_by_token_hash(text) FROM licentra_app"
    )
    idx_drop_lookup = executed.index(
        "DROP FUNCTION IF EXISTS public.lookup_invite_by_token_hash(text)"
    )
    idx_drop_list = executed.index("DROP FUNCTION IF EXISTS public.list_organization_ids()")
    idx_reset = executed.index("RESET ROLE")
    assert idx_set < idx_revoke_app < idx_drop_lookup < idx_reset
    assert idx_set < idx_drop_list < idx_reset

    drops = [s for s in executed if s.startswith("DROP POLICY IF EXISTS ")]
    assert len(drops) == 7
    for table in ("invites", "memberships", "organizations"):
        assert f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY" in executed
        assert f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY" in executed
    assert executed[-2] == (
        "REVOKE SELECT ON TABLE public.organizations, public.invites FROM licentra_dispatch"
    )
    assert executed[-1] == "REVOKE USAGE ON SCHEMA public FROM licentra_dispatch"
