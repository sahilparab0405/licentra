import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    InsufficientPrivilege,
    UniqueViolation,
)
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
from app.core.errors import ProblemError
from app.core.tenancy import tenant_begin, tenant_connect
from app.modules.agreements import service as agreements_service
from app.modules.agreements.models import Agreement
from app.modules.agreements.schemas import AgreementCreateRequest, AgreementStatus
from app.modules.audit.models import AuditEvent
from app.modules.audit.schemas import AuditAction
from app.modules.catalog import repository as catalog_repository
from app.modules.catalog import service as catalog_service
from app.modules.catalog.models import (
    Asset,
    AssetAgreement,
    Brand,
    Campaign,
    CampaignCreator,
    Creator,
)
from app.modules.catalog.schemas import (
    AssetCreateRequest,
    AssetType,
    AssetUpdateRequest,
    BrandCreateRequest,
    CampaignCreateRequest,
    CreatorCreateRequest,
)
from app.modules.identity import repository as identity_repository
from app.modules.identity import service as identity_service
from app.modules.identity.models import Organization, User

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"
_VALID_SHA256 = "a" * 64

_T08_TABLES = ("assets", "asset_agreements")

_EXPECTED_APP_PRIVS: dict[str, tuple[bool, bool, bool, bool, bool, bool, bool]] = {
    "assets": (True, True, True, False, False, False, False),
    "asset_agreements": (True, True, False, True, False, False, False),
}


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run T08 PostgreSQL security tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set for catalog/FK/cleanup assertions.")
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
                for model in (
                    AssetAgreement,
                    Asset,
                    Agreement,
                    CampaignCreator,
                    Campaign,
                    Creator,
                    Brand,
                ):
                    conn.execute(delete(model).where(model.org_id.in_(org_ids)))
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
        display_name=f"T08 {label}",
        password=_PW,
    )
    assert issued.body.active_org_id is not None
    sess = identity_service.get_authenticated_session(engine, settings, issued.raw_session_token)
    ctx = identity_service.resolve_active_org_context(engine, sess)
    return issued.body.active_org_id, issued.body.user.id, ctx


def _seed_graph(
    engine: Engine,
    ctx: identity_service.ActiveOrgContext,
    *,
    label: str,
) -> dict[str, uuid.UUID]:
    brand = catalog_service.create_brand(engine, ctx, BrandCreateRequest(name=f"Brand {label}"))
    creator = catalog_service.create_creator(
        engine, ctx, CreatorCreateRequest(name=f"Creator {label}")
    )
    campaign = catalog_service.create_campaign(
        engine, ctx, CampaignCreateRequest(brand_id=brand.id, name=f"Campaign {label}")
    )
    agreement = agreements_service.create_agreement(
        engine,
        ctx,
        AgreementCreateRequest(
            brand_id=brand.id,
            creator_id=creator.id,
            campaign_id=campaign.id,
            title=f"Agreement {label}",
            status=AgreementStatus.ACTIVE,
        ),
    )
    asset = catalog_service.create_asset(
        engine,
        ctx,
        AssetCreateRequest(
            campaign_id=campaign.id,
            creator_id=creator.id,
            type=AssetType.VIDEO,
            title=f"Asset {label}",
            external_url=f"https://cdn.example.com/{label}.mp4",
            sha256=_VALID_SHA256,
            delivered_on=date(2027, 2, 1),
            first_published_on=date(2027, 3, 1),
        ),
    )
    link, created = catalog_service.link_agreement_to_asset(
        engine, ctx, asset_id=asset.id, agreement_id=agreement.id
    )
    assert created is True
    return {
        "brand": brand.id,
        "creator": creator.id,
        "campaign": campaign.id,
        "agreement": agreement.id,
        "asset": asset.id,
        "link": link.id,
    }


def _assert_pg_constraint(
    exc_info: pytest.ExceptionInfo[IntegrityError],
    expected_type: type[BaseException],
    constraint: str,
) -> None:
    orig = exc_info.value.orig
    assert isinstance(orig, expected_type), f"Expected {expected_type.__name__}, got {orig!r}"
    diag = getattr(orig, "diag", None)
    assert getattr(diag, "constraint_name", None) == constraint


def test_t08_catalog_owners_sequences_privileges_and_forced_rls() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        verify_runtime_role(app_engine)
        with admin_engine.connect() as conn:
            owner_rows = conn.execute(
                text(
                    "SELECT tablename, tableowner FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename = ANY(:tables)"
                ),
                {"tables": list(_T08_TABLES)},
            ).all()
            assert {str(r[0]): str(r[1]) for r in owner_rows} == {
                tbl: "licentra_owner" for tbl in _T08_TABLES
            }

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
                    {"tables": list(_T08_TABLES)},
                )
                .scalars()
                .all()
            )
            assert sequences == []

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
                {"tables": list(_T08_TABLES)},
            ).all()
            assert public_privs == [], f"Unexpected PUBLIC grants: {public_privs!r}"

            rls_rows = conn.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = ANY(:tables)"
                ),
                {"tables": list(_T08_TABLES)},
            ).all()
            assert len(rls_rows) == 2
            for relname, enabled, forced in rls_rows:
                assert enabled is True, f"{relname} missing ENABLE ROW LEVEL SECURITY"
                assert forced is True, f"{relname} missing FORCE ROW LEVEL SECURITY"

            pol_rows = conn.execute(
                text(
                    "SELECT tablename, policyname, cmd, roles, qual, with_check "
                    "FROM pg_policies WHERE schemaname = 'public' "
                    "AND tablename = ANY(:tables)"
                ),
                {"tables": list(_T08_TABLES)},
            ).all()
            assert len(pol_rows) == 2
            for tbl, pol_name, cmd, roles, qual, with_check in pol_rows:
                assert pol_name == "tenant", f"Unexpected policy on {tbl}"
                assert cmd == "ALL"
                assert tuple(sorted(str(r) for r in roles)) == ("public",)
                assert "app.org_id" in str(qual) and "current_setting" in str(qual)
                assert "app.org_id" in str(with_check) and "current_setting" in str(with_check)

        # Runtime role denials: no DELETE on assets, no UPDATE on asset_agreements.
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "priv_a")
        org_ids.append(org_a)
        user_ids.append(user_a)
        seeded = _seed_graph(app_engine, ctx_a, label="priv")

        with pytest.raises(ProgrammingError) as del_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(delete(Asset).where(Asset.id == seeded["asset"]))
        assert isinstance(del_exc.value.orig, InsufficientPrivilege)

        with pytest.raises(ProgrammingError) as upd_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    update(AssetAgreement)
                    .where(AssetAgreement.id == seeded["link"])
                    .values(agreement_id=seeded["agreement"])
                )
        assert isinstance(upd_exc.value.orig, InsufficientPrivilege)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t08_asset_and_link_rls_tenant_isolation_and_pagination() -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "rls_a")
        org_b, user_b, ctx_b = _register_owner(app_engine, settings, "rls_b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        a_ids = _seed_graph(app_engine, ctx_a, label="orga")
        b_ids = _seed_graph(app_engine, ctx_b, label="orgb")

        # Missing tenant context yields zero rows.
        with tenant_connect(app_engine, org_id=None, user_id=None) as conn:
            assert conn.execute(select(func.count(Asset.id))).scalar_one() == 0
            assert conn.execute(select(func.count(AssetAgreement.id))).scalar_one() == 0

        # Org A sees only Org A rows; cross-tenant UPDATE/DELETE affect 0 rows.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            asset_ids = set(conn.execute(select(Asset.id)).scalars().all())
            link_ids = set(conn.execute(select(AssetAgreement.id)).scalars().all())
            assert asset_ids == {a_ids["asset"]}
            assert link_ids == {a_ids["link"]}
            assert (
                conn.execute(
                    update(Asset).where(Asset.id == b_ids["asset"]).values(title="Stolen")
                ).rowcount
                == 0
            )
            assert (
                conn.execute(
                    delete(AssetAgreement).where(AssetAgreement.id == b_ids["link"])
                ).rowcount
                == 0
            )

        # Cross-tenant INSERT blocked by RLS WITH CHECK policy.
        with pytest.raises(ProgrammingError) as ins_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(Asset).values(
                        id=uuid.uuid4(),
                        org_id=org_b,
                        campaign_id=b_ids["campaign"],
                        creator_id=b_ids["creator"],
                        type="video",
                        title="Injected",
                        created_by=user_a,
                    )
                )
        assert isinstance(ins_exc.value.orig, InsufficientPrivilege)
        assert "row-level security policy" in str(ins_exc.value.orig).lower()

        # Service-level cross-tenant reads/writes/links return 404 without audit events.
        for fn, code in (
            (
                lambda: catalog_service.get_asset(app_engine, ctx_a, asset_id=b_ids["asset"]),
                "asset_not_found",
            ),
            (
                lambda: catalog_service.update_asset(
                    app_engine,
                    ctx_a,
                    asset_id=b_ids["asset"],
                    payload=AssetUpdateRequest(title="Blocked"),
                ),
                "asset_not_found",
            ),
            (
                lambda: catalog_service.create_asset(
                    app_engine,
                    ctx_a,
                    AssetCreateRequest(
                        campaign_id=b_ids["campaign"],
                        creator_id=a_ids["creator"],
                        type=AssetType.IMAGE,
                        title="Foreign Campaign",
                    ),
                ),
                "campaign_not_found",
            ),
            (
                lambda: catalog_service.create_asset(
                    app_engine,
                    ctx_a,
                    AssetCreateRequest(
                        campaign_id=a_ids["campaign"],
                        creator_id=b_ids["creator"],
                        type=AssetType.IMAGE,
                        title="Foreign Creator",
                    ),
                ),
                "creator_not_found",
            ),
            (
                lambda: catalog_service.link_agreement_to_asset(
                    app_engine,
                    ctx_a,
                    asset_id=a_ids["asset"],
                    agreement_id=b_ids["agreement"],
                ),
                "agreement_not_found",
            ),
            (
                lambda: catalog_service.link_agreement_to_asset(
                    app_engine,
                    ctx_a,
                    asset_id=b_ids["asset"],
                    agreement_id=a_ids["agreement"],
                ),
                "asset_not_found",
            ),
            (
                lambda: catalog_service.unlink_agreement_from_asset(
                    app_engine,
                    ctx_a,
                    asset_id=a_ids["asset"],
                    agreement_id=b_ids["agreement"],
                ),
                "agreement_not_found",
            ),
        ):
            with pytest.raises(ProblemError) as exc_info:
                fn()
            assert exc_info.value.status_code == 404
            assert exc_info.value.code == code

        # Confirm the rejected cross-tenant calls emitted zero additional audit events.
        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.action == AuditAction.ASSET_CREATED.value,
                    )
                ).scalar_one()
                == 1
            )
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.action == AuditAction.ASSET_AGREEMENT_LINKED.value,
                    )
                ).scalar_one()
                == 1
            )
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.action.in_(
                            [
                                AuditAction.ASSET_UPDATED.value,
                                AuditAction.ASSET_AGREEMENT_UNLINKED.value,
                            ]
                        ),
                    )
                ).scalar_one()
                == 0
            )

        # Tie-breaking cursor pagination + optional campaign_id/creator_id filters.
        shared_ts = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
        page_ids = [uuid.UUID(f"00000000-0000-0000-0000-00000000030{i}") for i in range(1, 5)]
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            for idx, aid in enumerate(page_ids, start=1):
                conn.execute(
                    insert(Asset).values(
                        id=aid,
                        org_id=org_a,
                        campaign_id=a_ids["campaign"],
                        creator_id=a_ids["creator"],
                        type="image",
                        title=f"Page {idx}",
                        created_at=shared_ts,
                        updated_at=shared_ts,
                        created_by=user_a,
                    )
                )

        seen: list[uuid.UUID] = []
        cursor: str | None = None
        for _ in range(5):
            page = catalog_service.list_assets(
                app_engine,
                ctx_a,
                campaign_id=a_ids["campaign"],
                creator_id=a_ids["creator"],
                cursor=cursor,
                limit=2,
            )
            seen.extend(item.id for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert cursor is None
        assert set(page_ids).issubset(set(seen))
        assert len(seen) == len(set(seen))
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t08_composite_fks_checks_and_unique_constraints() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "fk_a")
        org_b, user_b, ctx_b = _register_owner(app_engine, settings, "fk_b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        a_ids = _seed_graph(app_engine, ctx_a, label="fka")
        b_ids = _seed_graph(app_engine, ctx_b, label="fkb")

        # Cross-tenant composite FKs rejected directly by PostgreSQL (bypassing RLS as admin).
        with pytest.raises(IntegrityError) as fk_camp:
            with admin_engine.begin() as conn:
                conn.execute(
                    insert(Asset).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        campaign_id=b_ids["campaign"],
                        creator_id=a_ids["creator"],
                        type="video",
                        title="Bad Campaign",
                        created_by=user_a,
                    )
                )
        _assert_pg_constraint(fk_camp, ForeignKeyViolation, "fk_assets_org_campaign")

        with pytest.raises(IntegrityError) as fk_creator:
            with admin_engine.begin() as conn:
                conn.execute(
                    insert(Asset).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        campaign_id=a_ids["campaign"],
                        creator_id=b_ids["creator"],
                        type="video",
                        title="Bad Creator",
                        created_by=user_a,
                    )
                )
        _assert_pg_constraint(fk_creator, ForeignKeyViolation, "fk_assets_org_creator")

        with pytest.raises(IntegrityError) as fk_asset:
            with admin_engine.begin() as conn:
                conn.execute(
                    insert(AssetAgreement).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        asset_id=b_ids["asset"],
                        agreement_id=a_ids["agreement"],
                        created_by=user_a,
                    )
                )
        _assert_pg_constraint(fk_asset, ForeignKeyViolation, "fk_asset_agreements_org_asset")

        with pytest.raises(IntegrityError) as fk_agr:
            with admin_engine.begin() as conn:
                conn.execute(
                    insert(AssetAgreement).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        asset_id=a_ids["asset"],
                        agreement_id=b_ids["agreement"],
                        created_by=user_a,
                    )
                )
        _assert_pg_constraint(fk_agr, ForeignKeyViolation, "fk_asset_agreements_org_agreement")

        # CHECK constraints on assets.
        with pytest.raises(IntegrityError) as ck_type:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(Asset).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        campaign_id=a_ids["campaign"],
                        creator_id=a_ids["creator"],
                        type="podcast",
                        title="Bad Type",
                        created_by=user_a,
                    )
                )
        _assert_pg_constraint(ck_type, CheckViolation, "ck_assets_type")

        with pytest.raises(IntegrityError) as ck_loc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(Asset).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        campaign_id=a_ids["campaign"],
                        creator_id=a_ids["creator"],
                        type="video",
                        title="Both Locations",
                        external_url="https://cdn.example.com/a.mp4",
                        storage_key="org/a.mp4",
                        created_by=user_a,
                    )
                )
        _assert_pg_constraint(ck_loc, CheckViolation, "ck_assets_location_exclusive")

        for bad_sha in ("A" * 64, "a" * 63, "z" * 64):
            with pytest.raises(IntegrityError) as ck_sha:
                with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                    conn.execute(
                        insert(Asset).values(
                            id=uuid.uuid4(),
                            org_id=org_a,
                            campaign_id=a_ids["campaign"],
                            creator_id=a_ids["creator"],
                            type="video",
                            title="Bad Hash",
                            sha256=bad_sha,
                            created_by=user_a,
                        )
                    )
            _assert_pg_constraint(ck_sha, CheckViolation, "ck_assets_sha256_hex")

        # No artificial ordering constraint between delivered_on and first_published_on.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            conn.execute(
                insert(Asset).values(
                    id=uuid.uuid4(),
                    org_id=org_a,
                    campaign_id=a_ids["campaign"],
                    creator_id=a_ids["creator"],
                    type="story",
                    title="Delivered After Pub",
                    delivered_on=date(2027, 4, 15),
                    first_published_on=date(2027, 3, 1),
                    created_by=user_a,
                )
            )

        # Duplicate asset-agreement link rejected by unique constraint.
        with pytest.raises(IntegrityError) as uq_link:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(AssetAgreement).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        asset_id=a_ids["asset"],
                        agreement_id=a_ids["agreement"],
                        created_by=user_a,
                    )
                )
        _assert_pg_constraint(uq_link, UniqueViolation, "uq_asset_agreements_org_asset_agreement")
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t08_audit_atomicity_and_transaction_rollback() -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "aud_a")
        org_ids.append(org_a)
        user_ids.append(user_a)

        brand = catalog_service.create_brand(app_engine, ctx_a, BrandCreateRequest(name="B"))
        creator = catalog_service.create_creator(app_engine, ctx_a, CreatorCreateRequest(name="C"))
        campaign = catalog_service.create_campaign(
            app_engine, ctx_a, CampaignCreateRequest(brand_id=brand.id, name="Camp")
        )
        agreement = agreements_service.create_agreement(
            app_engine,
            ctx_a,
            AgreementCreateRequest(
                brand_id=brand.id, creator_id=creator.id, title="Agr", status=AgreementStatus.DRAFT
            ),
        )

        # Failing audit write rolls back create_asset cleanly.
        with (
            patch(
                "app.modules.audit.service.record_event",
                side_effect=RuntimeError("simulated audit failure"),
            ),
            pytest.raises(RuntimeError, match="simulated audit failure"),
        ):
            catalog_service.create_asset(
                app_engine,
                ctx_a,
                AssetCreateRequest(
                    campaign_id=campaign.id,
                    creator_id=creator.id,
                    type=AssetType.VIDEO,
                    title="Must Roll Back",
                ),
            )

        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert conn.execute(select(func.count(Asset.id))).scalar_one() == 0
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.action == AuditAction.ASSET_CREATED.value
                    )
                ).scalar_one()
                == 0
            )

        asset = catalog_service.create_asset(
            app_engine,
            ctx_a,
            AssetCreateRequest(
                campaign_id=campaign.id,
                creator_id=creator.id,
                type=AssetType.VIDEO,
                title="Original Title",
            ),
        )

        # Failing audit write rolls back update_asset and link_agreement_to_asset.
        with (
            patch(
                "app.modules.audit.service.record_event",
                side_effect=RuntimeError("simulated update audit failure"),
            ),
            pytest.raises(RuntimeError, match="simulated update audit failure"),
        ):
            catalog_service.update_asset(
                app_engine,
                ctx_a,
                asset_id=asset.id,
                payload=AssetUpdateRequest(title="Rolled Back Title"),
            )

        with (
            patch(
                "app.modules.audit.service.record_event",
                side_effect=RuntimeError("simulated link audit failure"),
            ),
            pytest.raises(RuntimeError, match="simulated link audit failure"),
        ):
            catalog_service.link_agreement_to_asset(
                app_engine,
                ctx_a,
                asset_id=asset.id,
                agreement_id=agreement.id,
            )

        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert conn.execute(select(Asset.title).where(Asset.id == asset.id)).scalar_one() == (
                "Original Title"
            )
            assert conn.execute(select(func.count(AssetAgreement.id))).scalar_one() == 0
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.action.in_(
                            [
                                AuditAction.ASSET_UPDATED.value,
                                AuditAction.ASSET_AGREEMENT_LINKED.value,
                            ]
                        )
                    )
                ).scalar_one()
                == 0
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t08_concurrent_asset_agreement_link_is_idempotent() -> None:
    engine_a = create_db_engine(_app_url())
    engine_b = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(engine_a, settings, "conc_a")
        org_ids.append(org_a)
        user_ids.append(user_a)

        brand = catalog_service.create_brand(engine_a, ctx_a, BrandCreateRequest(name="Brand"))
        creator = catalog_service.create_creator(engine_a, ctx_a, CreatorCreateRequest(name="Cr"))
        campaign = catalog_service.create_campaign(
            engine_a, ctx_a, CampaignCreateRequest(brand_id=brand.id, name="Camp")
        )
        agr1 = agreements_service.create_agreement(
            engine_a,
            ctx_a,
            AgreementCreateRequest(
                brand_id=brand.id,
                creator_id=creator.id,
                title="Agr 1",
                status=AgreementStatus.ACTIVE,
            ),
        )
        agr2 = agreements_service.create_agreement(
            engine_a,
            ctx_a,
            AgreementCreateRequest(
                brand_id=brand.id,
                creator_id=creator.id,
                title="Agr 2",
                status=AgreementStatus.ACTIVE,
            ),
        )
        asset = catalog_service.create_asset(
            engine_a,
            ctx_a,
            AssetCreateRequest(
                campaign_id=campaign.id,
                creator_id=creator.id,
                type=AssetType.VIDEO,
                title="Hero Reel",
            ),
        )

        # Synchronize two independent connections before the org lock.
        lock_barrier = threading.Barrier(2)
        real_lock = identity_repository.get_organization_for_update

        def _sync_lock(*args: object, **kwargs: object) -> object:
            lock_barrier.wait(timeout=10.0)
            return real_lock(*args, **kwargs)  # type: ignore[arg-type]

        def _worker(eng: object) -> tuple[uuid.UUID, bool]:
            res, created = catalog_service.link_agreement_to_asset(
                eng,  # type: ignore[arg-type]
                ctx_a,
                asset_id=asset.id,
                agreement_id=agr1.id,
                raw_request_id=f"req-{uuid.uuid4().hex[:8]}",
            )
            return res.id, created

        with (
            patch(
                "app.modules.identity.repository.get_organization_for_update",
                side_effect=_sync_lock,
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            results = [
                f.result(timeout=15.0)
                for f in (pool.submit(_worker, engine_a), pool.submit(_worker, engine_b))
            ]

        assert sorted(created for _link_id, created in results) == [False, True]
        assert results[0][0] == results[1][0]

        with tenant_connect(engine_a, org_id=org_a, user_id=user_a) as conn:
            assert (
                conn.execute(
                    select(func.count(AssetAgreement.id)).where(
                        AssetAgreement.org_id == org_a,
                        AssetAgreement.asset_id == asset.id,
                        AssetAgreement.agreement_id == agr1.id,
                    )
                ).scalar_one()
                == 1
            )
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.action == AuditAction.ASSET_AGREEMENT_LINKED.value,
                    )
                ).scalar_one()
                == 1
            )

        # Raw concurrent repository insert (no org lock) proves ON CONFLICT DO NOTHING.
        insert_barrier = threading.Barrier(2)

        def _raw_insert(eng: object) -> uuid.UUID | None:
            with tenant_begin(
                eng,  # type: ignore[arg-type]
                org_id=org_a,
                user_id=user_a,
            ) as conn:
                insert_barrier.wait(timeout=10.0)
                rec = catalog_repository.insert_asset_agreement_if_absent(
                    conn,
                    link_id=uuid.uuid4(),
                    org_id=org_a,
                    asset_id=asset.id,
                    agreement_id=agr2.id,
                    created_by=user_a,
                )
                return rec.id if rec is not None else None

        with ThreadPoolExecutor(max_workers=2) as pool:
            raw_results = [
                f.result(timeout=15.0)
                for f in (pool.submit(_raw_insert, engine_a), pool.submit(_raw_insert, engine_b))
            ]
        assert sum(1 for item in raw_results if item is not None) == 1
        assert sum(1 for item in raw_results if item is None) == 1

        # Unlink emits one audit event; repeat unlink returns 404 without extra audit.
        catalog_service.unlink_agreement_from_asset(
            engine_a, ctx_a, asset_id=asset.id, agreement_id=agr1.id
        )
        with pytest.raises(ProblemError) as exc_repeat:
            catalog_service.unlink_agreement_from_asset(
                engine_a, ctx_a, asset_id=asset.id, agreement_id=agr1.id
            )
        assert exc_repeat.value.status_code == 404
        assert exc_repeat.value.code == "asset_agreement_not_found"

        with tenant_connect(engine_a, org_id=org_a, user_id=user_a) as conn:
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.action == AuditAction.ASSET_AGREEMENT_UNLINKED.value,
                    )
                ).scalar_one()
                == 1
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        engine_a.dispose()
        engine_b.dispose()


def test_t08_pool_size_one_context_resets_after_commit_rollback_and_exception() -> None:
    pool_engine = create_engine(
        _app_url(),
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
    )
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(pool_engine, settings, "pool_a")
        org_ids.append(org_a)
        user_ids.append(user_a)
        _seed_graph(pool_engine, ctx_a, label="pool")

        def _assert_reset(expected_pid: int) -> None:
            with pool_engine.connect() as conn:
                with conn.begin():
                    pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
                    org_val = conn.execute(
                        text("SELECT current_setting('app.org_id', true)")
                    ).scalar_one()
                    user_val = conn.execute(
                        text("SELECT current_setting('app.user_id', true)")
                    ).scalar_one()
                    asset_count = conn.execute(select(func.count(Asset.id))).scalar_one()
                    link_count = conn.execute(select(func.count(AssetAgreement.id))).scalar_one()
            assert pid == expected_pid
            assert org_val in ("", None)
            assert user_val in ("", None)
            assert int(asset_count) == 0
            assert int(link_count) == 0

        # 1. After normal commit
        with tenant_begin(pool_engine, org_id=org_a, user_id=user_a) as conn:
            pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert conn.execute(select(func.count(Asset.id))).scalar_one() == 1
        _assert_reset(pid)

        # 2. After explicit rollback (tenant_connect always rolls back)
        with tenant_connect(pool_engine, org_id=org_a, user_id=user_a) as conn:
            assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
            assert conn.execute(select(func.count(AssetAgreement.id))).scalar_one() == 1
        _assert_reset(pid)

        # 3. After exception inside tenant_begin
        with pytest.raises(RuntimeError, match="forced pool error"):
            with tenant_begin(pool_engine, org_id=org_a, user_id=user_a) as conn:
                assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
                assert conn.execute(select(func.count(Asset.id))).scalar_one() == 1
                raise RuntimeError("forced pool error")
        _assert_reset(pid)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        pool_engine.dispose()
