"""Real PostgreSQL 17 integration tests for migration 0012 idempotency_keys.

Note: named ``test_idempotency_db.py`` (not ``test_rights_*.py``) so CI's DB-less
``rights_engine`` coverage step does not collect this PostgreSQL-only suite.
"""

import hashlib
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege
from sqlalchemy import Engine, QueuePool, create_engine, delete, select, text
from sqlalchemy.exc import ProgrammingError

from app.core import idempotency
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.errors import ProblemError
from app.core.security import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, SESSION_COOKIE_NAME
from app.core.tenancy import tenant_begin, tenant_connect
from app.jobs.models import Job
from app.main import create_app
from app.modules.agreements import service as agreements_service
from app.modules.agreements.models import Agreement, Document
from app.modules.agreements.pdf_validate import ValidatedPdf
from app.modules.agreements.schemas import AgreementCreateRequest, DocumentKind
from app.modules.audit.models import AuditEvent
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
from tests.pdf_fixtures import make_clauses_fixture_pdf, make_low_text_pdf

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-idem-proxy-shared-secret"
_SECRET_KEY = "pg-idem-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"
_APP_ORG_EXPR = "(NULLIF(current_setting('app.org_id'::text, true), ''::text))::uuid"


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run idempotency PostgreSQL tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set for catalog/cleanup assertions.")
    return url


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=_app_url(),  # type: ignore[arg-type]
        deployment_profile="full",
        app_origin=_ORIGIN,
        demo_enabled=False,
        uploads_enabled=True,
        registration_enabled=True,
        ai_provider="disabled",
        storage_backend="local",
        storage_local_path=str(tmp_path),
        proxy_shared_secret=_PROXY_SECRET,  # type: ignore[arg-type]
        secret_key=_SECRET_KEY,  # type: ignore[arg-type]
    )


def _cleanup_admin(*, org_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    admin_engine = create_db_engine(_admin_url())
    try:
        with admin_engine.begin() as conn:
            if org_ids:
                for model in (
                    idempotency.IdempotencyKey,
                    Job,
                    Document,
                    Agreement,
                    Campaign,
                    Creator,
                    Brand,
                    AuditEvent,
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
) -> tuple[uuid.UUID, uuid.UUID, identity_service.ActiveOrgContext, str, str]:
    issued = identity_service.register_user(
        engine,
        settings,
        email=f"idem.{label}.{uuid.uuid4().hex[:10]}@example.com",
        display_name=f"Idem {label}",
        password=_PW,
    )
    assert issued.body.active_org_id is not None
    sess = identity_service.get_authenticated_session(engine, settings, issued.raw_session_token)
    ctx = identity_service.resolve_active_org_context(engine, sess)
    return (
        issued.body.active_org_id,
        issued.body.user.id,
        ctx,
        issued.raw_session_token,
        issued.csrf_token,
    )


def _seed_agreement(
    engine: Engine,
    ctx: identity_service.ActiveOrgContext,
    label: str,
) -> uuid.UUID:
    brand = catalog_service.create_brand(engine, ctx, BrandCreateRequest(name=f"Brand {label}"))
    creator = catalog_service.create_creator(
        engine, ctx, CreatorCreateRequest(name=f"Creator {label}")
    )
    campaign = catalog_service.create_campaign(
        engine, ctx, CampaignCreateRequest(brand_id=brand.id, name=f"Campaign {label}")
    )
    agr = agreements_service.create_agreement(
        engine,
        ctx,
        AgreementCreateRequest(
            brand_id=brand.id,
            creator_id=creator.id,
            campaign_id=campaign.id,
            title=f"Agreement {label}",
        ),
    )
    return agr.id


def _pdf(raw: bytes) -> ValidatedPdf:
    return ValidatedPdf(data=raw, sha256=hashlib.sha256(raw).hexdigest(), page_count=1)


def _headers(csrf: str, idem_key: str) -> dict[str, str]:
    return {
        "X-Proxy-Secret": _PROXY_SECRET,
        "X-Client-IP": "198.51.100.10",
        "Origin": _ORIGIN,
        CSRF_HEADER_NAME: csrf,
        "Idempotency-Key": idem_key,
    }


def _list_stored_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


def test_0012_catalog_privileges_forced_rls_and_tenant_isolation(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings(tmp_path)
    storage = LocalStorageAdapter(tmp_path)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        with admin_engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity, pg_get_userbyid(relowner) "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = 'idempotency_keys'"
                )
            ).one()
            assert row == (True, True, "licentra_owner")
            pol = conn.execute(
                text(
                    "SELECT qual, with_check FROM pg_policies "
                    "WHERE schemaname = 'public' AND tablename = 'idempotency_keys' "
                    "AND policyname = 'tenant'"
                )
            ).one()
            assert pol[0] == f"(org_id = {_APP_ORG_EXPR})"
            assert pol[1] == f"(org_id = {_APP_ORG_EXPR})"
            privs = conn.execute(
                text(
                    "SELECT "
                    "has_table_privilege('licentra_app', 'public.idempotency_keys', 'SELECT'), "
                    "has_table_privilege('licentra_app', 'public.idempotency_keys', 'INSERT'), "
                    "has_table_privilege('licentra_app', 'public.idempotency_keys', 'UPDATE'), "
                    "has_table_privilege('licentra_app', 'public.idempotency_keys', 'DELETE')"
                )
            ).one()
            assert privs == (True, True, False, False)
            for role_name in ("licentra_dispatch", "licentra_purge"):
                role_privs = conn.execute(
                    text(
                        "SELECT "
                        "has_table_privilege(:r, 'public.idempotency_keys', 'SELECT'), "
                        "has_table_privilege(:r, 'public.idempotency_keys', 'INSERT'), "
                        "has_table_privilege(:r, 'public.idempotency_keys', 'UPDATE'), "
                        "has_table_privilege(:r, 'public.idempotency_keys', 'DELETE')"
                    ),
                    {"r": role_name},
                ).one()
                assert role_privs == (False, False, False, False), role_name
            public_privs = (
                conn.execute(
                    text(
                        "SELECT acl.privilege_type "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "CROSS JOIN LATERAL aclexplode("
                        "COALESCE(c.relacl, acldefault('r', c.relowner))) AS acl "
                        "LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee "
                        "WHERE n.nspname = 'public' AND c.relname = 'idempotency_keys' "
                        "AND (acl.grantee = 0 OR grantee.rolname = 'public') "
                        "AND acl.privilege_type IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')"
                    )
                )
                .scalars()
                .all()
            )
            assert public_privs == []

        org_a, user_a, ctx_a, _tok_a, _csrf_a = _register_owner(app_engine, settings, "iso-a")
        org_b, user_b, ctx_b, _tok_b, _csrf_b = _register_owner(app_engine, settings, "iso-b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])
        agr_a = _seed_agreement(app_engine, ctx_a, "iso-a")
        agr_b = _seed_agreement(app_engine, ctx_b, "iso-b")
        pdf = _pdf(make_clauses_fixture_pdf())

        # Same idempotency key is independent across tenants.
        res_a = agreements_service.upload_document_with_idempotency(
            app_engine,
            ctx_a,
            storage,
            agreement_id=agr_a,
            kind=DocumentKind.BASE,
            validated_pdf=pdf,
            uploads_enabled=True,
            idempotency_key="shared-tenant-key",
        )
        res_b = agreements_service.upload_document_with_idempotency(
            app_engine,
            ctx_b,
            storage,
            agreement_id=agr_b,
            kind=DocumentKind.BASE,
            validated_pdf=pdf,
            uploads_enabled=True,
            idempotency_key="shared-tenant-key",
        )
        assert res_a.replayed is False and res_b.replayed is False
        assert res_a.body.id != res_b.body.id

        # Missing app.org_id hides rows; org B cannot see org A's row.
        with app_engine.connect() as conn:
            assert conn.execute(select(idempotency.IdempotencyKey.id)).all() == []
        with tenant_connect(app_engine, org_id=org_b, user_id=user_b) as conn:
            seen = conn.execute(
                select(idempotency.IdempotencyKey.org_id).where(
                    idempotency.IdempotencyKey.org_id == org_a
                )
            ).all()
            assert seen == []

        # licentra_app cannot UPDATE or DELETE stored idempotency records.
        for stmt in (
            text("UPDATE public.idempotency_keys SET key = 'tampered'"),
            delete(idempotency.IdempotencyKey),
        ):
            with pytest.raises(ProgrammingError) as exc_info:
                with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
                    conn.execute(stmt)
            assert isinstance(exc_info.value.orig, InsufficientPrivilege)
    finally:
        app_engine.dispose()
        admin_engine.dispose()
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)


def test_0012_http_replay_conflict_cross_agreement_and_rollback(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings(tmp_path)
    storage = LocalStorageAdapter(tmp_path)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a, raw_tok, csrf = _register_owner(app_engine, settings, "http")
        org_ids.append(org_a)
        user_ids.append(user_a)
        agr_1 = _seed_agreement(app_engine, ctx_a, "http-1")
        agr_2 = _seed_agreement(app_engine, ctx_a, "http-2")
        pdf_1 = make_clauses_fixture_pdf()
        pdf_2 = make_low_text_pdf("Different agreement PDF text for conflict.")

        app = create_app(settings=settings, engine=app_engine, startup_check=lambda _: None)
        app.state.storage_adapter = storage
        with TestClient(app, base_url=_ORIGIN) as client:
            client.cookies.set(SESSION_COOKIE_NAME, raw_tok)
            client.cookies.set(CSRF_COOKIE_NAME, csrf)

            r1 = client.post(
                f"/api/v1/agreements/{agr_1}/documents",
                data={"kind": "base"},
                files={"file": ("a.pdf", pdf_1, "application/pdf")},
                headers=_headers(csrf, "upload-key-1"),
            )
            assert r1.status_code == 202
            assert "Idempotent-Replay" not in r1.headers
            assert "storage_key" not in r1.json()

            # Identical sequential replay returns exact stored response with replay header.
            r2 = client.post(
                f"/api/v1/agreements/{agr_1}/documents",
                data={"kind": "base"},
                files={"file": ("a.pdf", pdf_1, "application/pdf")},
                headers=_headers(csrf, "upload-key-1"),
            )
            assert r2.status_code == 202
            assert r2.headers["Idempotent-Replay"] == "true"
            assert r2.json() == r1.json()

            # Different body or different agreement with same key returns 409.
            r_diff_pdf = client.post(
                f"/api/v1/agreements/{agr_1}/documents",
                data={"kind": "base"},
                files={"file": ("b.pdf", pdf_2, "application/pdf")},
                headers=_headers(csrf, "upload-key-1"),
            )
            assert r_diff_pdf.status_code == 409
            assert r_diff_pdf.json()["code"] == "idempotency_key_conflict"

            r_diff_agr = client.post(
                f"/api/v1/agreements/{agr_2}/documents",
                data={"kind": "base"},
                files={"file": ("a.pdf", pdf_1, "application/pdf")},
                headers=_headers(csrf, "upload-key-1"),
            )
            assert r_diff_agr.status_code == 409
            assert r_diff_agr.json()["code"] == "idempotency_key_conflict"

        # Rollback leaves zero document/idempotency rows and cleans up storage object.
        files_before = set(_list_stored_files(tmp_path))
        with patch.object(
            idempotency,
            "insert_idempotency_record",
            side_effect=RuntimeError("simulated_failure"),
        ):
            with pytest.raises(RuntimeError, match="simulated_failure"):
                agreements_service.upload_document_with_idempotency(
                    app_engine,
                    ctx_a,
                    storage,
                    agreement_id=agr_2,
                    kind=DocumentKind.BASE,
                    validated_pdf=_pdf(pdf_2),
                    uploads_enabled=True,
                    idempotency_key="rollback-key",
                )
        assert set(_list_stored_files(tmp_path)) == files_before
        with admin_engine.connect() as conn:
            assert (
                conn.execute(
                    select(Document.id).where(
                        Document.org_id == org_a, Document.agreement_id == agr_2
                    )
                ).all()
                == []
            )
            assert (
                conn.execute(
                    select(idempotency.IdempotencyKey.id).where(
                        idempotency.IdempotencyKey.org_id == org_a,
                        idempotency.IdempotencyKey.key == "rollback-key",
                    )
                ).all()
                == []
            )
    finally:
        app_engine.dispose()
        admin_engine.dispose()
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)


def test_0012_concurrent_identical_and_different_body_and_pool_reset(tmp_path: Path) -> None:
    app_engine = create_engine(
        _app_url(),
        poolclass=QueuePool,
        pool_size=4,
        max_overflow=4,
        future=True,
    )
    pool1_engine = create_engine(
        _app_url(),
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        future=True,
    )
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings(tmp_path)
    storage = LocalStorageAdapter(tmp_path)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a, _tok, _csrf = _register_owner(app_engine, settings, "conc")
        org_ids.append(org_a)
        user_ids.append(user_a)
        agr_1 = _seed_agreement(app_engine, ctx_a, "conc-1")
        agr_2 = _seed_agreement(app_engine, ctx_a, "conc-2")
        pdf_1 = _pdf(make_clauses_fixture_pdf())
        pdf_2 = _pdf(make_low_text_pdf("Second concurrent payload body."))

        # 1. Concurrent identical uploads -> 1 doc, 1 job, 1 file, both return same IDs.
        barrier_same = threading.Barrier(2, timeout=10)
        orig_put = storage.put_bytes

        def _sync_put(key: str, data: bytes, *, content_type: str) -> None:
            orig_put(key, data, content_type=content_type)
            barrier_same.wait()

        with patch.object(storage, "put_bytes", side_effect=_sync_put):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futs = [
                    pool.submit(
                        agreements_service.upload_document_with_idempotency,
                        app_engine,
                        ctx_a,
                        storage,
                        agreement_id=agr_1,
                        kind=DocumentKind.BASE,
                        validated_pdf=pdf_1,
                        uploads_enabled=True,
                        idempotency_key="barrier-same",
                    )
                    for _ in range(2)
                ]
                results = [f.result(timeout=20) for f in futs]

        assert sorted(r.replayed for r in results) == [False, True]
        assert results[0].body.id == results[1].body.id
        assert results[0].body.job_id == results[1].body.job_id
        assert len(_list_stored_files(tmp_path)) == 1
        with admin_engine.connect() as conn:
            assert (
                len(
                    conn.execute(
                        select(Document.id).where(
                            Document.org_id == org_a, Document.agreement_id == agr_1
                        )
                    ).all()
                )
                == 1
            )
            assert len(conn.execute(select(Job.id).where(Job.org_id == org_a)).all()) == 1

        # 2. Concurrent same-key different-body uploads -> 1 success, 1 409, no orphan object.
        barrier_diff = threading.Barrier(2, timeout=10)

        def _sync_put_diff(key: str, data: bytes, *, content_type: str) -> None:
            orig_put(key, data, content_type=content_type)
            barrier_diff.wait()

        def _attempt_diff(pdf: ValidatedPdf, kind: DocumentKind) -> str:
            try:
                agreements_service.upload_document_with_idempotency(
                    app_engine,
                    ctx_a,
                    storage,
                    agreement_id=agr_2,
                    kind=kind,
                    validated_pdf=pdf,
                    uploads_enabled=True,
                    idempotency_key="barrier-diff",
                )
                return "ok"
            except ProblemError as exc:
                return f"{exc.status_code}:{exc.code}"

        with patch.object(storage, "put_bytes", side_effect=_sync_put_diff):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_attempt_diff, pdf_1, DocumentKind.BASE)
                f2 = pool.submit(_attempt_diff, pdf_2, DocumentKind.AMENDMENT)
                outcomes = sorted([f1.result(timeout=20), f2.result(timeout=20)])

        assert outcomes == ["409:idempotency_key_conflict", "ok"]
        assert len(_list_stored_files(tmp_path)) == 2

        # 3. Pool-size-1 tenant context resets cleanly after commit, rollback, and exception.
        def _assert_reset(expected_pid: int) -> None:
            with pool1_engine.connect() as conn:
                assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == expected_pid
                assert conn.execute(
                    text("SELECT current_setting('app.org_id', true)")
                ).scalar_one() in ("", None)
                assert conn.execute(
                    text("SELECT current_setting('app.user_id', true)")
                ).scalar_one() in ("", None)
                assert conn.execute(select(idempotency.IdempotencyKey.id)).all() == []

        # After commit:
        with tenant_begin(pool1_engine, org_id=org_a, user_id=user_a) as conn:
            pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert conn.execute(select(idempotency.IdempotencyKey.id)).all() != []
        _assert_reset(pid)

        # After explicit rollback:
        with tenant_begin(pool1_engine, org_id=org_a, user_id=user_a) as conn:
            assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid
            assert conn.execute(select(idempotency.IdempotencyKey.id)).all() != []
            conn.rollback()
        _assert_reset(pid)

        # After exception inside transaction:
        with pytest.raises(RuntimeError, match="forced_pool_reset"):
            with tenant_begin(pool1_engine, org_id=org_a, user_id=user_a) as conn:
                assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid
                assert conn.execute(select(idempotency.IdempotencyKey.id)).all() != []
                raise RuntimeError("forced_pool_reset")
        _assert_reset(pid)
    finally:
        app_engine.dispose()
        pool1_engine.dispose()
        admin_engine.dispose()
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
