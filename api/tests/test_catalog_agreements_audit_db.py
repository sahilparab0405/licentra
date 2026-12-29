import os
import uuid
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
from psycopg.errors import ForeignKeyViolation, InsufficientPrivilege
from sqlalchemy import (
    Engine,
    QueuePool,
    create_engine,
    delete,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError, ProgrammingError

from app.core.config import Settings
from app.core.db import create_db_engine, verify_runtime_role
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.agreements import service as agreements_service
from app.modules.agreements.models import Agreement
from app.modules.agreements.schemas import AgreementCreateRequest, AgreementStatus
from app.modules.audit import service as audit_service
from app.modules.audit.models import AuditEvent
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog.models import Brand, Campaign, CampaignCreator, Creator
from app.modules.identity import service as identity_service
from app.modules.identity.models import Organization, User

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"

_T07_TABLES = (
    "brands",
    "creators",
    "campaigns",
    "campaign_creators",
    "agreements",
    "audit_events",
)

_EXPECTED_APP_PRIVS: dict[str, tuple[bool, bool, bool, bool, bool, bool, bool]] = {
    "brands": (True, True, True, False, False, False, False),
    "creators": (True, True, True, False, False, False, False),
    "campaigns": (True, True, True, False, False, False, False),
    "campaign_creators": (True, True, False, True, False, False, False),
    "agreements": (True, True, True, False, False, False, False),
    "audit_events": (True, True, False, False, False, False, False),
}


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run T07 PostgreSQL security tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set for catalog/rollback assertions.")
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


def _cleanup_admin(*, org_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    admin_engine = create_db_engine(_admin_url())
    try:
        with admin_engine.begin() as conn:
            if org_ids:
                conn.execute(delete(Organization).where(Organization.id.in_(org_ids)))
            if user_ids:
                conn.execute(delete(User).where(User.id.in_(user_ids)))
    finally:
        admin_engine.dispose()


def _register_owner(
    engine: Engine,
    settings: Settings,
    label: str,
) -> tuple[uuid.UUID, uuid.UUID, identity_service.ActiveOrgContext]:
    issued = identity_service.register_user(
        engine,
        settings,
        email=f"{label}.{uuid.uuid4().hex[:10]}@example.com",
        display_name=f"T07 {label}",
        password=_PW,
    )
    assert issued.body.active_org_id is not None
    sess = identity_service.get_authenticated_session(engine, settings, issued.raw_session_token)
    ctx = identity_service.resolve_active_org_context(engine, sess)
    return issued.body.active_org_id, issued.body.user.id, ctx


def _seed_tenant_rows(
    engine: Engine,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    label: str,
) -> dict[str, uuid.UUID]:
    ids = {
        "brand": uuid.uuid4(),
        "creator": uuid.uuid4(),
        "campaign": uuid.uuid4(),
        "link": uuid.uuid4(),
        "agreement": uuid.uuid4(),
        "audit": uuid.uuid4(),
    }
    with tenant_begin(engine, org_id=org_id, user_id=user_id) as conn:
        conn.execute(
            insert(Brand).values(
                id=ids["brand"], org_id=org_id, name=f"Brand {label}", created_by=user_id
            )
        )
        conn.execute(
            insert(Creator).values(
                id=ids["creator"], org_id=org_id, name=f"Creator {label}", created_by=user_id
            )
        )
        conn.execute(
            insert(Campaign).values(
                id=ids["campaign"],
                org_id=org_id,
                brand_id=ids["brand"],
                name=f"Campaign {label}",
                start_date=date(2027, 3, 1),
                end_date=date(2027, 3, 31),
                created_by=user_id,
            )
        )
        conn.execute(
            insert(CampaignCreator).values(
                id=ids["link"],
                org_id=org_id,
                campaign_id=ids["campaign"],
                creator_id=ids["creator"],
                created_by=user_id,
            )
        )
        conn.execute(
            insert(Agreement).values(
                id=ids["agreement"],
                org_id=org_id,
                brand_id=ids["brand"],
                creator_id=ids["creator"],
                campaign_id=ids["campaign"],
                title=f"Agreement {label}",
                timezone="UTC",
                status="draft",
                created_by=user_id,
            )
        )
        conn.execute(
            insert(AuditEvent).values(
                id=ids["audit"],
                org_id=org_id,
                actor_id=user_id,
                action="brand.created",
                entity_type="brand",
                entity_id=ids["brand"],
                before=None,
                after={"name": f"Brand {label}"},
                request_id=f"req-{label}",
                created_by=user_id,
            )
        )
    return ids


def _assert_fk_violation(exc_info: pytest.ExceptionInfo[IntegrityError], constraint: str) -> None:
    orig = exc_info.value.orig
    assert isinstance(orig, ForeignKeyViolation), f"Expected ForeignKeyViolation, got {orig!r}"
    diag = getattr(orig, "diag", None)
    assert getattr(diag, "constraint_name", None) == constraint


def test_t07_catalog_owners_sequences_privileges_and_rls_policies() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    try:
        verify_runtime_role(app_engine)
        with admin_engine.connect() as conn:
            # Table ownership.
            owner_rows = conn.execute(
                text(
                    "SELECT tablename, tableowner FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename = ANY(:tables)"
                ),
                {"tables": list(_T07_TABLES)},
            ).all()
            assert {str(r[0]): str(r[1]) for r in owner_rows} == {
                tbl: "licentra_owner" for tbl in _T07_TABLES
            }

            # Zero dependent sequences.
            sequences = (
                conn.execute(
                    text(
                        "SELECT seq.relname FROM pg_class seq "
                        "JOIN pg_namespace seq_ns ON seq_ns.oid = seq.relnamespace "
                        "JOIN pg_depend dep ON dep.objid = seq.oid "
                        "JOIN pg_class tbl ON tbl.oid = dep.refobjid "
                        "JOIN pg_namespace tbl_ns ON tbl_ns.oid = tbl.relnamespace "
                        "WHERE seq.relkind = 'S' AND seq_ns.nspname = 'public' "
                        "AND dep.classid = 'pg_class'::regclass "
                        "AND dep.refclassid = 'pg_class'::regclass "
                        "AND dep.deptype IN ('a', 'i') "
                        "AND tbl_ns.nspname = 'public' AND tbl.relname = ANY(:tables)"
                    ),
                    {"tables": list(_T07_TABLES)},
                )
                .scalars()
                .all()
            )
            assert sequences == []

            # Exact licentra_app table privileges and zero PUBLIC grants.
            for tbl, expected_privs in _EXPECTED_APP_PRIVS.items():
                privs = conn.execute(
                    text(
                        "SELECT "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'SELECT'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'INSERT'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'UPDATE'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'DELETE'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'TRUNCATE'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'REFERENCES'), "
                        "has_table_privilege("
                        "'licentra_app', format('public.%I', CAST(:t AS text)), 'TRIGGER')"
                    ),
                    {"t": tbl},
                ).one()
                assert tuple(privs) == expected_privs, f"Unexpected app privs on {tbl}: {privs!r}"

            public_privs = conn.execute(
                text(
                    "SELECT c.relname, acl.privilege_type "
                    "FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner)))"
                    " AS acl "
                    "LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee "
                    "WHERE n.nspname = 'public' AND c.relname = ANY(:tables) "
                    "AND grantee.rolname IS NULL"
                ),
                {"tables": list(_T07_TABLES)},
            ).all()
            assert public_privs == [], f"Unexpected PUBLIC grants: {public_privs!r}"

            # ENABLE and FORCE RLS on all 6 tables.
            rls_rows = conn.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = ANY(:tables)"
                ),
                {"tables": list(_T07_TABLES)},
            ).all()
            assert len(rls_rows) == 6
            for relname, enabled, forced in rls_rows:
                assert enabled is True, f"{relname} missing ENABLE ROW LEVEL SECURITY"
                assert forced is True, f"{relname} missing FORCE ROW LEVEL SECURITY"

            # Exact tenant policies (USING and WITH CHECK both check app.org_id).
            pol_rows = conn.execute(
                text(
                    "SELECT tablename, policyname, cmd, roles, qual, with_check "
                    "FROM pg_policies WHERE schemaname = 'public' "
                    "AND tablename = ANY(:tables)"
                ),
                {"tables": list(_T07_TABLES)},
            ).all()
            assert len(pol_rows) == 6
            pol_map = {str(r[0]): r for r in pol_rows}
            for tbl in _T07_TABLES:
                _t, pol_name, cmd, roles, qual, with_check = pol_map[tbl]
                assert pol_name == "tenant"
                assert cmd == "ALL"
                assert tuple(sorted(str(r) for r in roles)) == ("public",)
                assert "app.org_id" in str(qual) and "current_setting" in str(qual)
                assert "app.org_id" in str(with_check) and "current_setting" in str(with_check)
    finally:
        app_engine.dispose()
        admin_engine.dispose()


def test_t07_rls_missing_context_cross_tenant_isolation_and_context_reset() -> None:
    app_engine = create_db_engine(_app_url())
    pool_engine = create_engine(_app_url(), poolclass=QueuePool, pool_size=1, max_overflow=0)
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, _ctx_a = _register_owner(app_engine, settings, "rls_t07_a")
        org_b, user_b, _ctx_b = _register_owner(app_engine, settings, "rls_t07_b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        rows_a = _seed_tenant_rows(app_engine, org_id=org_a, user_id=user_a, label="A")
        rows_b = _seed_tenant_rows(app_engine, org_id=org_b, user_id=user_b, label="B")

        # 1. Missing context: reads return 0 rows and writes fail with InsufficientPrivilege.
        with app_engine.connect() as conn:
            for model in (Brand, Creator, Campaign, CampaignCreator, Agreement, AuditEvent):
                assert conn.execute(select(model.id)).all() == []

        bad_inserts = (
            insert(Brand).values(id=uuid.uuid4(), org_id=org_a, name="NoCtx"),
            insert(Creator).values(id=uuid.uuid4(), org_id=org_a, name="NoCtx"),
            insert(Campaign).values(
                id=uuid.uuid4(), org_id=org_a, brand_id=rows_a["brand"], name="NoCtx"
            ),
            insert(CampaignCreator).values(
                id=uuid.uuid4(),
                org_id=org_a,
                campaign_id=rows_a["campaign"],
                creator_id=rows_a["creator"],
            ),
            insert(Agreement).values(
                id=uuid.uuid4(),
                org_id=org_a,
                brand_id=rows_a["brand"],
                creator_id=rows_a["creator"],
                title="NoCtx",
            ),
            insert(AuditEvent).values(
                id=uuid.uuid4(),
                org_id=org_a,
                action="brand.created",
                entity_type="brand",
                entity_id=rows_a["brand"],
            ),
        )
        for stmt in bad_inserts:
            with pytest.raises(ProgrammingError) as exc_noctx:
                with app_engine.begin() as conn:
                    conn.execute(stmt)
            assert isinstance(exc_noctx.value.orig, InsufficientPrivilege)

        # 2. Org A sees only Org A rows and cannot UPDATE/DELETE Org B rows.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert conn.execute(select(Brand.id)).scalars().all() == [rows_a["brand"]]
            assert conn.execute(select(Creator.id)).scalars().all() == [rows_a["creator"]]
            assert conn.execute(select(Campaign.id)).scalars().all() == [rows_a["campaign"]]
            assert conn.execute(select(CampaignCreator.id)).scalars().all() == [rows_a["link"]]
            assert conn.execute(select(Agreement.id)).scalars().all() == [rows_a["agreement"]]
            assert conn.execute(select(AuditEvent.id)).scalars().all() == [rows_a["audit"]]

            assert (
                conn.execute(
                    update(Brand).where(Brand.id == rows_b["brand"]).values(name="Hijacked")
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    update(Creator).where(Creator.id == rows_b["creator"]).values(name="Hijacked")
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    update(Campaign)
                    .where(Campaign.id == rows_b["campaign"])
                    .values(name="Hijacked")
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    update(Agreement)
                    .where(Agreement.id == rows_b["agreement"])
                    .values(title="Hijacked")
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    delete(CampaignCreator).where(CampaignCreator.id == rows_b["link"])
                ).rowcount
                == 0
            )

        # 3. WITH CHECK blocks Org A from inserting rows carrying org_id=org_b.
        cross_inserts = (
            insert(Brand).values(id=uuid.uuid4(), org_id=org_b, name="Cross"),
            insert(Creator).values(id=uuid.uuid4(), org_id=org_b, name="Cross"),
            insert(Campaign).values(
                id=uuid.uuid4(), org_id=org_b, brand_id=rows_b["brand"], name="Cross"
            ),
            insert(CampaignCreator).values(
                id=uuid.uuid4(),
                org_id=org_b,
                campaign_id=rows_b["campaign"],
                creator_id=rows_b["creator"],
            ),
            insert(Agreement).values(
                id=uuid.uuid4(),
                org_id=org_b,
                brand_id=rows_b["brand"],
                creator_id=rows_b["creator"],
                title="Cross",
            ),
            insert(AuditEvent).values(
                id=uuid.uuid4(),
                org_id=org_b,
                action="brand.created",
                entity_type="brand",
                entity_id=rows_b["brand"],
            ),
        )
        for stmt in cross_inserts:
            with pytest.raises(ProgrammingError) as exc_cross:
                with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                    conn.execute(stmt)
            assert isinstance(exc_cross.value.orig, InsufficientPrivilege)

        # 4. Pool size 1: context resets after commit, rollback, and exception.
        pids: set[int] = set()

        def _assert_clean_pool() -> None:
            with pool_engine.connect() as conn:
                pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
                assert conn.execute(
                    text("SELECT current_setting('app.org_id', true)")
                ).scalar_one() in (
                    None,
                    "",
                )
                assert conn.execute(select(Brand.id)).all() == []
                assert conn.execute(select(AuditEvent.id)).all() == []

        with tenant_begin(pool_engine, org_id=org_a, user_id=user_a) as conn:
            pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
            assert conn.execute(select(Brand.id)).scalars().all() == [rows_a["brand"]]
        _assert_clean_pool()

        with tenant_connect(pool_engine, org_id=org_b, user_id=user_b) as conn:
            pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
            assert conn.execute(select(Brand.id)).scalars().all() == [rows_b["brand"]]
        _assert_clean_pool()

        with pytest.raises(RuntimeError, match="forced"):
            with tenant_begin(pool_engine, org_id=org_a, user_id=user_a) as conn:
                pids.add(int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()))
                raise RuntimeError("forced")
        _assert_clean_pool()
        assert len(pids) == 1

        # Org B rows remain intact.
        with tenant_connect(app_engine, org_id=org_b, user_id=user_b) as conn:
            assert (
                conn.execute(select(Brand.name).where(Brand.id == rows_b["brand"])).scalar_one()
                == "Brand B"
            )
            assert (
                conn.execute(
                    select(Agreement.title).where(Agreement.id == rows_b["agreement"])
                ).scalar_one()
                == "Agreement B"
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        pool_engine.dispose()


def test_m2_2_composite_foreign_keys_reject_cross_tenant_links() -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, _ctx_a = _register_owner(app_engine, settings, "fk_a")
        org_b, user_b, _ctx_b = _register_owner(app_engine, settings, "fk_b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        rows_a = _seed_tenant_rows(app_engine, org_id=org_a, user_id=user_a, label="A")
        rows_b = _seed_tenant_rows(app_engine, org_id=org_b, user_id=user_b, label="B")

        # Valid same-tenant agreement with nullable campaign_id succeeds.
        standing_id = uuid.uuid4()
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            conn.execute(
                insert(Agreement).values(
                    id=standing_id,
                    org_id=org_a,
                    brand_id=rows_a["brand"],
                    creator_id=rows_a["creator"],
                    campaign_id=None,
                    title="Standing Null Campaign",
                    timezone="UTC",
                    status="active",
                    created_by=user_a,
                )
            )

        # All 6 cross-tenant composite FK cases must be rejected by PostgreSQL.
        fk_cases = [
            (
                insert(Campaign).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    brand_id=rows_b["brand"],
                    name="Cross Brand",
                ),
                "fk_campaigns_org_brand",
            ),
            (
                insert(CampaignCreator).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    campaign_id=rows_b["campaign"],
                    creator_id=rows_a["creator"],
                ),
                "fk_campaign_creators_org_campaign",
            ),
            (
                insert(CampaignCreator).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    campaign_id=rows_a["campaign"],
                    creator_id=rows_b["creator"],
                ),
                "fk_campaign_creators_org_creator",
            ),
            (
                insert(Agreement).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    brand_id=rows_b["brand"],
                    creator_id=rows_a["creator"],
                    campaign_id=None,
                    title="Cross Brand Agreement",
                ),
                "fk_agreements_org_brand",
            ),
            (
                insert(Agreement).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    brand_id=rows_a["brand"],
                    creator_id=rows_b["creator"],
                    campaign_id=None,
                    title="Cross Creator Agreement",
                ),
                "fk_agreements_org_creator",
            ),
            (
                insert(Agreement).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    brand_id=rows_a["brand"],
                    creator_id=rows_a["creator"],
                    campaign_id=rows_b["campaign"],
                    title="Cross Campaign Agreement",
                ),
                "fk_agreements_org_campaign",
            ),
        ]
        for stmt, expected_constraint in fk_cases:
            with pytest.raises(IntegrityError) as exc_fk:
                with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                    conn.execute(stmt)
            _assert_fk_violation(exc_fk, expected_constraint)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_m2_3_audit_immutability_and_bidirectional_transaction_rollback() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "aud_a")
        org_ids.append(org_a)
        user_ids.append(user_a)
        seeded = _seed_tenant_rows(app_engine, org_id=org_a, user_id=user_a, label="A")

        # UPDATE, DELETE, and TRUNCATE on audit_events must be denied for licentra_app.
        for sql_stmt in (
            update(AuditEvent).where(AuditEvent.id == seeded["audit"]).values(action="tampered"),
            delete(AuditEvent).where(AuditEvent.id == seeded["audit"]),
            text("TRUNCATE TABLE public.audit_events"),
        ):
            with pytest.raises(ProgrammingError) as exc_priv:
                with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                    conn.execute(sql_stmt)
            assert isinstance(exc_priv.value.orig, InsufficientPrivilege)

        # Case A: business mutation + real record_event, then forced rollback -> neither persists.
        rollback_brand_id = uuid.uuid4()
        with pytest.raises(RuntimeError, match="force_rollback_case_a"):
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(Brand).values(
                        id=rollback_brand_id,
                        org_id=org_a,
                        name="Should Roll Back",
                        created_by=user_a,
                    )
                )
                audit_service.record_event(
                    conn,
                    org_id=org_a,
                    actor_id=user_a,
                    action=AuditAction.BRAND_CREATED,
                    entity_type=AuditEntityType.BRAND,
                    entity_id=rollback_brand_id,
                    before=None,
                    after={"id": rollback_brand_id, "name": "Should Roll Back"},
                    request_id="req-rollback-a",
                )
                raise RuntimeError("force_rollback_case_a")

        with admin_engine.connect() as conn:
            assert (
                conn.execute(
                    select(func.count(Brand.id)).where(Brand.id == rollback_brand_id)
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.entity_id == rollback_brand_id
                    )
                ).scalar_one()
                == 0
            )

        # Case B: create_agreement inserts row, then audit insert fails -> agreement rolls back.
        with (
            patch(
                "app.modules.audit.service.record_event",
                side_effect=RuntimeError("force_audit_failure_case_b"),
            ),
            pytest.raises(RuntimeError, match="force_audit_failure_case_b"),
        ):
            agreements_service.create_agreement(
                app_engine,
                ctx_a,
                AgreementCreateRequest(
                    brand_id=seeded["brand"],
                    creator_id=seeded["creator"],
                    campaign_id=seeded["campaign"],
                    title="Must Not Persist",
                    timezone="UTC",
                    status=AgreementStatus.DRAFT,
                ),
                raw_request_id="req-rollback-b",
            )

        with admin_engine.connect() as conn:
            assert (
                conn.execute(
                    select(func.count(Agreement.id)).where(
                        Agreement.org_id == org_a,
                        Agreement.title == "Must Not Persist",
                    )
                ).scalar_one()
                == 0
            )
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.id == seeded["audit"],
                    )
                ).scalar_one()
                == 1
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_cursor_pagination_equal_created_at_tie_breaking_agreements_and_audit() -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "page_a")
        org_ids.append(org_a)
        user_ids.append(user_a)

        shared_ts = datetime(2026, 12, 29, 12, 0, 0, tzinfo=UTC)
        brand_id = uuid.uuid4()
        creator_id = uuid.uuid4()
        agr_ids = [uuid.UUID(f"00000000-0000-0000-0000-00000000010{i}") for i in range(1, 6)]
        aud_ids = [uuid.UUID(f"00000000-0000-0000-0000-00000000020{i}") for i in range(1, 6)]

        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            conn.execute(
                insert(Brand).values(id=brand_id, org_id=org_a, name="P Brand", created_by=user_a)
            )
            conn.execute(
                insert(Creator).values(
                    id=creator_id, org_id=org_a, name="P Creator", created_by=user_a
                )
            )
            for idx, aid in enumerate(agr_ids, start=1):
                conn.execute(
                    insert(Agreement).values(
                        id=aid,
                        org_id=org_a,
                        brand_id=brand_id,
                        creator_id=creator_id,
                        title=f"Agreement {idx}",
                        timezone="UTC",
                        status="draft",
                        created_at=shared_ts,
                        updated_at=shared_ts,
                        created_by=user_a,
                    )
                )
            for idx, ev_id in enumerate(aud_ids, start=1):
                conn.execute(
                    insert(AuditEvent).values(
                        id=ev_id,
                        org_id=org_a,
                        actor_id=user_a,
                        action="brand.created",
                        entity_type="brand",
                        entity_id=brand_id,
                        before=None,
                        after={"idx": idx},
                        request_id=f"req-page-{idx}",
                        created_at=shared_ts,
                        created_by=user_a,
                    )
                )

        # Walk agreements with limit=2 across 3 pages.
        seen_agr: list[uuid.UUID] = []
        cursor: str | None = None
        for _ in range(5):
            page = agreements_service.list_agreements(app_engine, ctx_a, cursor=cursor, limit=2)
            seen_agr.extend(item.id for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert cursor is None
        assert seen_agr == sorted(agr_ids, reverse=True)
        assert len(seen_agr) == len(set(seen_agr)) == 5

        # Walk audit events with limit=2 across 3 pages.
        seen_aud: list[uuid.UUID] = []
        cursor = None
        for _ in range(5):
            aud_page = audit_service.list_events(app_engine, ctx_a, cursor=cursor, limit=2)
            seen_aud.extend(item.id for item in aud_page.items)
            cursor = aud_page.next_cursor
            if cursor is None:
                break
        assert cursor is None
        assert seen_aud == sorted(aud_ids, reverse=True)
        assert len(seen_aud) == len(set(seen_aud)) == 5
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
