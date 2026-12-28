"""Enable forced RLS on org/membership/invite tables and add dispatch functions.

Revision ID: 0003_rls_and_dispatch_functions
Revises: 0002_orgs_memberships_invites
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_rls_and_dispatch_functions"
down_revision: str | Sequence[str] | None = "0002_orgs_memberships_invites"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
_APP_USER_EXPR = "NULLIF(current_setting('app.user_id', true), '')::uuid"

_LOOKUP_INVITE_SQL = """
CREATE FUNCTION public.lookup_invite_by_token_hash(p_token_hash text)
RETURNS TABLE(org_id uuid)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT i.org_id
    FROM public.invites AS i
    WHERE i.token_hash = p_token_hash
      AND i.used_at IS NULL
      AND i.expires_at > pg_catalog.now()
$$
""".strip()

_LIST_ORG_IDS_SQL = """
CREATE FUNCTION public.list_organization_ids()
RETURNS TABLE(org_id uuid)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT o.id
    FROM public.organizations AS o
    ORDER BY o.id
$$
""".strip()


def _require_dispatch_set_role() -> None:
    bind = op.get_bind()
    row = bind.execute(
        sa.text(
            "SELECT current_user AS current_role, "
            "to_regrole('licentra_dispatch') IS NOT NULL AS role_exists"
        )
    ).one()
    current_role = str(row[0])
    role_exists = bool(row[1])
    if current_role != "licentra_owner":
        raise RuntimeError(
            "Revision 0003_rls_and_dispatch_functions must run as 'licentra_owner' "
            f"(got {current_role!r})."
        )
    if not role_exists:
        raise RuntimeError(
            "Role 'licentra_dispatch' must exist before running revision "
            "0003_rls_and_dispatch_functions."
        )
    can_set = bool(
        bind.execute(
            sa.text("SELECT pg_has_role(current_user, 'licentra_dispatch', 'SET')")
        ).scalar_one()
    )
    if not can_set:
        raise RuntimeError(
            "Migration role 'licentra_owner' requires temporary SET membership in "
            "'licentra_dispatch' for revision 0003_rls_and_dispatch_functions. "
            "Grant it as an admin before running Alembic and revoke it immediately afterward: "
            "GRANT licentra_dispatch TO licentra_owner WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;"
        )


def upgrade() -> None:
    _require_dispatch_set_role()

    # Read-only access for licentra_dispatch to back narrow SECURITY DEFINER lookups.
    op.execute("GRANT USAGE ON SCHEMA public TO licentra_dispatch")
    op.execute("GRANT SELECT ON TABLE public.organizations, public.invites TO licentra_dispatch")

    # Enable and force RLS on organizations and all org_id-scoped tables.
    for table in ("organizations", "memberships", "invites"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")

    # organizations policies (3): tenant isolation, member discovery, dispatch ID listing.
    op.execute(
        "CREATE POLICY tenant ON public.organizations "
        "FOR ALL "
        f"USING (id = {_APP_ORG_EXPR}) "
        f"WITH CHECK (id = {_APP_ORG_EXPR})"
    )
    op.execute(
        "CREATE POLICY user_member_select ON public.organizations "
        "FOR SELECT TO licentra_app "
        "USING (EXISTS ("
        "SELECT 1 FROM public.memberships AS m "
        f"WHERE m.org_id = organizations.id AND m.user_id = {_APP_USER_EXPR}"
        "))"
    )
    op.execute(
        "CREATE POLICY dispatch_select ON public.organizations "
        "FOR SELECT TO licentra_dispatch "
        "USING (true)"
    )

    # memberships policies (2): tenant isolation, own-membership discovery.
    op.execute(
        "CREATE POLICY tenant ON public.memberships "
        "FOR ALL "
        f"USING (org_id = {_APP_ORG_EXPR}) "
        f"WITH CHECK (org_id = {_APP_ORG_EXPR})"
    )
    op.execute(
        "CREATE POLICY user_self_select ON public.memberships "
        "FOR SELECT "
        f"USING (user_id = {_APP_USER_EXPR})"
    )

    # invites policies (2): tenant isolation, dispatch token-hash lookup.
    op.execute(
        "CREATE POLICY tenant ON public.invites "
        "FOR ALL "
        f"USING (org_id = {_APP_ORG_EXPR}) "
        f"WITH CHECK (org_id = {_APP_ORG_EXPR})"
    )
    op.execute(
        "CREATE POLICY dispatch_select ON public.invites "
        "FOR SELECT TO licentra_dispatch "
        "USING (true)"
    )

    # Create functions directly as licentra_dispatch so proacl grantor is licentra_dispatch.
    # Grant CREATE on public only for the duration of this transaction.
    op.execute("GRANT CREATE ON SCHEMA public TO licentra_dispatch")
    op.execute("SET LOCAL ROLE licentra_dispatch")
    op.execute(_LOOKUP_INVITE_SQL)
    op.execute(_LIST_ORG_IDS_SQL)
    op.execute("REVOKE ALL ON FUNCTION public.lookup_invite_by_token_hash(text) FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION public.list_organization_ids() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.lookup_invite_by_token_hash(text) TO licentra_app")
    op.execute("RESET ROLE")
    op.execute("REVOKE CREATE ON SCHEMA public FROM licentra_dispatch")


def downgrade() -> None:
    _require_dispatch_set_role()

    op.execute("SET LOCAL ROLE licentra_dispatch")
    op.execute(
        "REVOKE EXECUTE ON FUNCTION public.lookup_invite_by_token_hash(text) FROM licentra_app"
    )
    op.execute("DROP FUNCTION IF EXISTS public.lookup_invite_by_token_hash(text)")
    op.execute("DROP FUNCTION IF EXISTS public.list_organization_ids()")
    op.execute("RESET ROLE")

    op.execute("DROP POLICY IF EXISTS dispatch_select ON public.invites")
    op.execute("DROP POLICY IF EXISTS tenant ON public.invites")
    op.execute("DROP POLICY IF EXISTS user_self_select ON public.memberships")
    op.execute("DROP POLICY IF EXISTS tenant ON public.memberships")
    op.execute("DROP POLICY IF EXISTS dispatch_select ON public.organizations")
    op.execute("DROP POLICY IF EXISTS user_member_select ON public.organizations")
    op.execute("DROP POLICY IF EXISTS tenant ON public.organizations")

    for table in ("invites", "memberships", "organizations"):
        op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")

    op.execute("REVOKE SELECT ON TABLE public.organizations, public.invites FROM licentra_dispatch")
    op.execute("REVOKE USAGE ON SCHEMA public FROM licentra_dispatch")
