"""Real PostgreSQL 17 integration & tenant-security tests for T12 documents (M4-1)."""

import hashlib
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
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
from app.jobs.models import Job
from app.modules.agreements import repository as agreements_repository
from app.modules.agreements import service as agreements_service
from app.modules.agreements.models import Agreement, Document, DocumentPage, TextBlock
from app.modules.agreements.pdf_validate import ValidatedPdf
from app.modules.agreements.schemas import (
    AgreementCreateRequest,
    AgreementStatus,
    DocumentKind,
)
from app.modules.audit.models import AuditEvent
from app.modules.audit.schemas import AuditAction, AuditEntityType
from app.modules.catalog import service as catalog_service
from app.modules.catalog.models import Brand, Campaign, Creator
from app.modules.catalog.schemas import (
    BrandCreateRequest,
    CampaignCreateRequest,
    CreatorCreateRequest,
)
from app.modules.identity import service as identity_service
from app.modules.identity.models import Organization, User
from app.storage.local import LocalStorageAdapter

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"

_EXPECTED_APP_PRIVS: tuple[bool, bool, bool, bool, bool, bool, bool] = (
    True,  # SELECT
    True,  # INSERT
    True,  # UPDATE
    False,  # DELETE
    False,  # TRUNCATE
    False,  # REFERENCES
    False,  # TRIGGER
)


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run T12 PostgreSQL security tests.")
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


def _make_validated_pdf(tag: bytes, *, page_count: int = 1) -> ValidatedPdf:
    data = b"%PDF-1.7\n%synthetic-" + tag + b"\n"
    return ValidatedPdf(
        data=data,
        sha256=hashlib.sha256(data).hexdigest(),
        page_count=page_count,
    )


def _cleanup_admin(*, org_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    admin_engine = create_db_engine(_admin_url())
    try:
        with admin_engine.begin() as conn:
            if org_ids:
                # Explicit reverse-FK deletion order (documents -> agreements is RESTRICT).
                for model in (
                    TextBlock,
                    DocumentPage,
                    Job,
                    Document,
                    Agreement,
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
        email=f"t12.{label}.{uuid.uuid4().hex[:10]}@example.com",
        display_name=f"T12 {label}",
        password=_PW,
    )
    assert issued.body.active_org_id is not None
    sess = identity_service.get_authenticated_session(engine, settings, issued.raw_session_token)
    ctx = identity_service.resolve_active_org_context(engine, sess)
    return issued.body.active_org_id, issued.body.user.id, ctx


def _seed_agreement(
    engine: Engine,
    ctx: identity_service.ActiveOrgContext,
    *,
    label: str,
) -> uuid.UUID:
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
    return agreement.id


def _assert_pg_constraint(
    exc_info: pytest.ExceptionInfo[IntegrityError],
    expected_type: type[BaseException],
    constraint: str,
) -> None:
    orig = exc_info.value.orig
    assert isinstance(orig, expected_type), f"Expected {expected_type.__name__}, got {orig!r}"
    diag = getattr(orig, "diag", None)
    assert getattr(diag, "constraint_name", None) == constraint


def test_t12_catalog_owners_sequences_privileges_and_forced_rls(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        verify_runtime_role(app_engine)
        with admin_engine.connect() as conn:
            owner = conn.execute(
                text(
                    "SELECT tableowner FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename = 'documents'"
                )
            ).scalar_one()
            assert str(owner) == "licentra_owner"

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
                        "AND tbl_ns.nspname = 'public' AND tbl.relname = 'documents'"
                    )
                )
                .scalars()
                .all()
            )
            assert sequences == []

            privs = conn.execute(
                text(
                    "SELECT "
                    "has_table_privilege('licentra_app', 'public.documents', 'SELECT'), "
                    "has_table_privilege('licentra_app', 'public.documents', 'INSERT'), "
                    "has_table_privilege('licentra_app', 'public.documents', 'UPDATE'), "
                    "has_table_privilege('licentra_app', 'public.documents', 'DELETE'), "
                    "has_table_privilege('licentra_app', 'public.documents', 'TRUNCATE'), "
                    "has_table_privilege('licentra_app', 'public.documents', 'REFERENCES'), "
                    "has_table_privilege('licentra_app', 'public.documents', 'TRIGGER')"
                )
            ).one()
            assert tuple(privs) == _EXPECTED_APP_PRIVS, f"Unexpected app privs: {privs!r}"

            public_privs = conn.execute(
                text(
                    "SELECT acl.privilege_type "
                    "FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner)))"
                    " AS acl "
                    "LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee "
                    "WHERE n.nspname = 'public' AND c.relname = 'documents' "
                    "AND grantee.rolname IS NULL"
                )
            ).all()
            assert public_privs == [], f"Unexpected PUBLIC grants: {public_privs!r}"

            enabled, forced = conn.execute(
                text(
                    "SELECT c.relrowsecurity, c.relforcerowsecurity "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = 'documents'"
                )
            ).one()
            assert enabled is True
            assert forced is True

            pol_rows = conn.execute(
                text(
                    "SELECT policyname, cmd, roles, qual, with_check "
                    "FROM pg_policies WHERE schemaname = 'public' AND tablename = 'documents'"
                )
            ).all()
            assert len(pol_rows) == 1
            pol_name, cmd, roles, qual, with_check = pol_rows[0]
            assert pol_name == "tenant"
            assert cmd == "ALL"
            assert tuple(sorted(str(r) for r in roles)) == ("public",)
            assert "app.org_id" in str(qual) and "current_setting" in str(qual)
            assert "app.org_id" in str(with_check) and "current_setting" in str(with_check)

        # Runtime DELETE denial as licentra_app.
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "priv_a")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(app_engine, ctx_a, label="priv")
        doc = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=_make_validated_pdf(b"priv"),
            uploads_enabled=True,
        )
        with pytest.raises(ProgrammingError) as del_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(delete(Document).where(Document.id == doc.id))
        assert isinstance(del_exc.value.orig, InsufficientPrivilege)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t12_document_rls_tenant_isolation_and_service_404s(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "rls_a")
        org_b, user_b, ctx_b = _register_owner(app_engine, settings, "rls_b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        ag_a = _seed_agreement(app_engine, ctx_a, label="a")
        ag_b = _seed_agreement(app_engine, ctx_b, label="b")
        doc_a = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=_make_validated_pdf(b"doc-a"),
            uploads_enabled=True,
        )
        doc_b = agreements_service.upload_document(
            app_engine,
            ctx_b,
            storage,
            agreement_id=ag_b,
            kind=DocumentKind.BASE,
            validated_pdf=_make_validated_pdf(b"doc-b"),
            uploads_enabled=True,
        )

        # Missing tenant context yields zero rows.
        with tenant_connect(app_engine, org_id=None, user_id=None) as conn:
            assert conn.execute(select(func.count(Document.id))).scalar_one() == 0

        # Org A sees only Org A rows; cross-tenant UPDATE affects 0 rows.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert set(conn.execute(select(Document.id)).scalars().all()) == {doc_a.id}
            assert (
                conn.execute(
                    update(Document)
                    .where(Document.id == doc_b.id)
                    .values(processing_status="failed")
                ).rowcount
                == 0
            )

        # Cross-tenant INSERT blocked by RLS WITH CHECK policy.
        with pytest.raises(ProgrammingError) as ins_exc:
            with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                conn.execute(
                    insert(Document).values(
                        id=uuid.uuid4(),
                        org_id=org_b,
                        agreement_id=ag_b,
                        kind="base",
                        version_no=9,
                        sha256="b" * 64,
                        storage_key=f"orgs/{org_b}/agreements/{ag_b}/documents/injected.pdf",
                        page_count=1,
                        processing_status="uploaded",
                        created_by=user_a,
                    )
                )
        assert isinstance(ins_exc.value.orig, InsufficientPrivilege)
        assert "row-level security policy" in str(ins_exc.value.orig).lower()

        # Service-level cross-tenant calls return 404 without writing storage or audit rows.
        org_a_files_before = set(storage.root.rglob("*.pdf"))
        with pytest.raises(ProblemError) as up_exc:
            agreements_service.upload_document(
                app_engine,
                ctx_a,
                storage,
                agreement_id=ag_b,
                kind=DocumentKind.AMENDMENT,
                validated_pdf=_make_validated_pdf(b"cross"),
                uploads_enabled=True,
            )
        assert up_exc.value.status_code == 404 and up_exc.value.code == "agreement_not_found"
        assert set(storage.root.rglob("*.pdf")) == org_a_files_before

        for fn in (
            lambda: agreements_service.get_document(app_engine, ctx_a, document_id=doc_b.id),
            lambda: agreements_service.get_document_file(
                app_engine, ctx_a, storage, document_id=doc_b.id
            ),
        ):
            with pytest.raises(ProblemError) as exc_info:
                fn()
            assert exc_info.value.status_code == 404
            assert exc_info.value.code == "document_not_found"

        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.action == AuditAction.DOCUMENT_UPLOADED.value,
                    )
                ).scalar_one()
                == 1
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t12_composite_fk_checks_and_unique_constraints(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "chk_a")
        org_b, user_b, ctx_b = _register_owner(app_engine, settings, "chk_b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        ag_a1 = _seed_agreement(app_engine, ctx_a, label="a1")
        ag_a2 = _seed_agreement(app_engine, ctx_a, label="a2")
        ag_b = _seed_agreement(app_engine, ctx_b, label="b")

        shared_pdf = _make_validated_pdf(b"shared")
        agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a1,
            kind=DocumentKind.BASE,
            validated_pdf=shared_pdf,
            uploads_enabled=True,
        )
        # Same SHA-256 on a DIFFERENT agreement in same org AND in another org are allowed.
        agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a2,
            kind=DocumentKind.BASE,
            validated_pdf=shared_pdf,
            uploads_enabled=True,
        )
        agreements_service.upload_document(
            app_engine,
            ctx_b,
            storage,
            agreement_id=ag_b,
            kind=DocumentKind.BASE,
            validated_pdf=shared_pdf,
            uploads_enabled=True,
        )

        # Admin bypasses RLS to prove composite FK rejects cross-tenant (org_a, ag_b).
        with pytest.raises(IntegrityError) as fk_exc:
            with admin_engine.begin() as conn:
                conn.execute(
                    insert(Document).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        agreement_id=ag_b,
                        kind="base",
                        version_no=1,
                        sha256="c" * 64,
                        storage_key="orgs/a/agreements/b/documents/x.pdf",
                        page_count=1,
                        processing_status="uploaded",
                        created_by=user_a,
                    )
                )
        _assert_pg_constraint(fk_exc, ForeignKeyViolation, "fk_documents_org_agreement")

        base_row = {
            "org_id": org_a,
            "agreement_id": ag_a1,
            "kind": "amendment",
            "version_no": 2,
            "sha256": "d" * 64,
            "storage_key": f"orgs/{org_a}/agreements/{ag_a1}/documents/check.pdf",
            "page_count": 1,
            "processing_status": "uploaded",
            "created_by": user_a,
        }

        for overrides, expected_exc, constraint_name in (
            ({"kind": "invalid"}, CheckViolation, "ck_documents_kind"),
            ({"processing_status": "queued"}, CheckViolation, "ck_documents_processing_status"),
            ({"version_no": 0}, CheckViolation, "ck_documents_version_no_positive"),
            ({"page_count": 0}, CheckViolation, "ck_documents_page_count_positive"),
            ({"sha256": "A" * 64}, CheckViolation, "ck_documents_sha256_hex"),
            ({"sha256": "abc"}, CheckViolation, "ck_documents_sha256_hex"),
            ({"storage_key": "   "}, CheckViolation, "ck_documents_storage_key_non_blank"),
            ({"version_no": 1}, UniqueViolation, "uq_documents_org_agreement_version"),
            ({"sha256": shared_pdf.sha256}, UniqueViolation, "uq_documents_org_agreement_sha256"),
        ):
            with pytest.raises(IntegrityError) as exc_info:
                with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                    conn.execute(
                        insert(Document).values(id=uuid.uuid4(), **{**base_row, **overrides})
                    )
            _assert_pg_constraint(exc_info, expected_exc, constraint_name)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t12_sequential_and_concurrent_version_allocation(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "conc")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(app_engine, ctx_a, label="conc")

        versions = [
            agreements_service.upload_document(
                app_engine,
                ctx_a,
                storage,
                agreement_id=ag_a,
                kind=DocumentKind.BASE if i == 0 else DocumentKind.AMENDMENT,
                validated_pdf=_make_validated_pdf(f"seq-{i}".encode()),
                uploads_enabled=True,
            ).version_no
            for i in range(3)
        ]
        assert versions == [1, 2, 3]

        # Concurrent distinct PDFs against one agreement allocate unique sequential versions {4, 5}.
        barrier_distinct = threading.Barrier(2)

        def _upload_distinct(idx: int) -> int:
            barrier_distinct.wait(timeout=10)
            res = agreements_service.upload_document(
                app_engine,
                ctx_a,
                storage,
                agreement_id=ag_a,
                kind=DocumentKind.EXTENSION,
                validated_pdf=_make_validated_pdf(f"race-{idx}".encode()),
                uploads_enabled=True,
            )
            return res.version_no

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_upload_distinct, 1)
            f2 = pool.submit(_upload_distinct, 2)
            assert sorted([f1.result(), f2.result()]) == [4, 5]

        # Concurrent duplicate SHA-256 against one agreement: 1 succeeds, 1 gets 409.
        dup_pdf = _make_validated_pdf(b"race-dup")
        barrier_dup = threading.Barrier(2)

        def _upload_dup() -> str:
            barrier_dup.wait(timeout=10)
            try:
                agreements_service.upload_document(
                    app_engine,
                    ctx_a,
                    storage,
                    agreement_id=ag_a,
                    kind=DocumentKind.AMENDMENT,
                    validated_pdf=dup_pdf,
                    uploads_enabled=True,
                )
                return "created"
            except ProblemError as exc:
                assert exc.status_code == 409
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            d1 = pool.submit(_upload_dup)
            d2 = pool.submit(_upload_dup)
            results = sorted([d1.result(), d2.result()])
        assert results == ["created", "duplicate_document"]

        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert (
                conn.execute(
                    select(func.count(Document.id)).where(
                        Document.agreement_id == ag_a,
                        Document.sha256 == dup_pdf.sha256,
                    )
                ).scalar_one()
                == 1
            )
            assert conn.execute(select(func.count(Document.id))).scalar_one() == 6
            assert (
                conn.execute(select(func.count(Job.id)).where(Job.org_id == org_a)).scalar_one()
                == 6
            )
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.action == AuditAction.DOCUMENT_UPLOADED.value,
                    )
                ).scalar_one()
                == 6
            )
        assert len(list(storage.root.rglob("*.pdf"))) == 6
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t12_conflict_mapping_and_storage_cleanup_from_real_pg_errors(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "conf")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(app_engine, ctx_a, label="conf")

        first_pdf = _make_validated_pdf(b"first")
        agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=first_pdf,
            uploads_enabled=True,
        )
        assert len(list(storage.root.rglob("*.pdf"))) == 1

        # 1. Real PG uq_documents_org_agreement_sha256 -> 409 duplicate_document + cleanup.
        with (
            patch.object(
                agreements_repository, "get_document_by_agreement_sha256", return_value=None
            ),
            patch.object(storage, "delete", wraps=storage.delete) as spy_del_sha,
            pytest.raises(ProblemError) as sha_exc,
        ):
            agreements_service.upload_document(
                app_engine,
                ctx_a,
                storage,
                agreement_id=ag_a,
                kind=DocumentKind.AMENDMENT,
                validated_pdf=first_pdf,
                uploads_enabled=True,
            )
        assert sha_exc.value.status_code == 409
        assert sha_exc.value.code == "duplicate_document"
        spy_del_sha.assert_called_once()
        assert len(list(storage.root.rglob("*.pdf"))) == 1

        # 2. Real PG uq_documents_org_agreement_version -> 409 document_version_conflict + cleanup.
        second_pdf = _make_validated_pdf(b"second")
        with (
            patch.object(agreements_repository, "next_document_version", return_value=1),
            patch.object(storage, "delete", wraps=storage.delete) as spy_del_ver,
            pytest.raises(ProblemError) as ver_exc,
        ):
            agreements_service.upload_document(
                app_engine,
                ctx_a,
                storage,
                agreement_id=ag_a,
                kind=DocumentKind.AMENDMENT,
                validated_pdf=second_pdf,
                uploads_enabled=True,
            )
        assert ver_exc.value.status_code == 409
        assert ver_exc.value.code == "document_version_conflict"
        spy_del_ver.assert_called_once()
        assert len(list(storage.root.rglob("*.pdf"))) == 1
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t12_audit_atomicity_and_rollback(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(app_engine, settings, "aud")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(app_engine, ctx_a, label="aud")

        ok_pdf = _make_validated_pdf(b"ok")
        doc = agreements_service.upload_document(
            app_engine,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=ok_pdf,
            uploads_enabled=True,
            raw_request_id="req-t12-ok",
        )
        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            entity_type, entity_id, request_id, after = conn.execute(
                select(
                    AuditEvent.entity_type,
                    AuditEvent.entity_id,
                    AuditEvent.request_id,
                    AuditEvent.after,
                ).where(
                    AuditEvent.org_id == org_a,
                    AuditEvent.action == AuditAction.DOCUMENT_UPLOADED.value,
                )
            ).one()
            assert entity_type == AuditEntityType.DOCUMENT.value
            assert entity_id == doc.id
            assert request_id == "req-t12-ok"
            assert after is not None
            assert after["sha256"] == ok_pdf.sha256
            assert after["version_no"] == 1
            assert "storage_key" not in after

        # Forced audit failure rolls back document row AND cleans up stored file.
        fail_pdf = _make_validated_pdf(b"fail")
        with (
            patch("app.modules.audit.service.record_event", side_effect=RuntimeError("audit boom")),
            patch.object(storage, "delete", wraps=storage.delete) as spy_delete,
            pytest.raises(RuntimeError, match="audit boom"),
        ):
            agreements_service.upload_document(
                app_engine,
                ctx_a,
                storage,
                agreement_id=ag_a,
                kind=DocumentKind.AMENDMENT,
                validated_pdf=fail_pdf,
                uploads_enabled=True,
            )
        spy_delete.assert_called_once()
        assert len(list(storage.root.rglob("*.pdf"))) == 1
        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert conn.execute(select(func.count(Document.id))).scalar_one() == 1
            assert (
                conn.execute(select(func.count(Job.id)).where(Job.org_id == org_a)).scalar_one()
                == 1
            )
            assert (
                conn.execute(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.org_id == org_a,
                        AuditEvent.action == AuditAction.DOCUMENT_UPLOADED.value,
                    )
                ).scalar_one()
                == 1
            )
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t12_pool_size_one_context_reset(tmp_path: Path) -> None:
    pooled = create_engine(
        _app_url(),
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_pre_ping=True,
    )
    settings = _make_settings()
    storage = LocalStorageAdapter(tmp_path / "storage")
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a = _register_owner(pooled, settings, "pool")
        org_ids.append(org_a)
        user_ids.append(user_a)
        ag_a = _seed_agreement(pooled, ctx_a, label="pool")
        agreements_service.upload_document(
            pooled,
            ctx_a,
            storage,
            agreement_id=ag_a,
            kind=DocumentKind.BASE,
            validated_pdf=_make_validated_pdf(b"pool"),
            uploads_enabled=True,
        )

        def _assert_reset(expected_pid: int) -> None:
            with pooled.connect() as conn:
                with conn.begin():
                    pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
                    org_val = conn.execute(
                        text("SELECT current_setting('app.org_id', true)")
                    ).scalar_one()
                    user_val = conn.execute(
                        text("SELECT current_setting('app.user_id', true)")
                    ).scalar_one()
                    doc_count = int(conn.execute(select(func.count(Document.id))).scalar_one())
            assert pid == expected_pid
            assert org_val in ("", None)
            assert user_val in ("", None)
            assert doc_count == 0

        # 1. After commit
        with tenant_begin(pooled, org_id=org_a, user_id=user_a) as conn:
            pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert conn.execute(select(func.count(Document.id))).scalar_one() == 1
        _assert_reset(pid)

        # 2. After rollback (tenant_connect always rolls back on exit)
        with tenant_connect(pooled, org_id=org_a, user_id=user_a) as conn:
            assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
            assert conn.execute(select(func.count(Document.id))).scalar_one() == 1
        _assert_reset(pid)

        # 3. After exception
        with pytest.raises(RuntimeError, match="boom"):
            with tenant_begin(pooled, org_id=org_a, user_id=user_a) as conn:
                assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
                assert conn.execute(select(func.count(Document.id))).scalar_one() == 1
                raise RuntimeError("boom")
        _assert_reset(pid)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        pooled.dispose()
