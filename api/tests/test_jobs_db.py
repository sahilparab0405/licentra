"""Real PostgreSQL 17 integration & security tests for T13 jobs (M4-2)."""

import os
import random
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    InsufficientPrivilege,
    InvalidParameterValue,
    UniqueViolation,
)
from sqlalchemy import QueuePool, create_engine, delete, func, insert, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from app.core.config import Settings
from app.core.db import create_db_engine, verify_runtime_role
from app.core.errors import PROBLEM_JSON_MEDIA_TYPE
from app.core.security import SESSION_COOKIE_NAME
from app.core.tenancy import tenant_begin, tenant_connect
from app.jobs import queue
from app.jobs.models import Job
from app.jobs.schemas import (
    LEASE_EXPIRED_MAX_ATTEMPTS_CODE,
    JobStage,
    JobStatus,
    LeaseLostError,
)
from app.main import create_app
from app.modules.identity import service as identity_service
from app.modules.identity.models import Organization, User

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-test-proxy-shared-secret"
_SECRET_KEY = "pg-test-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"

_DISPATCH_ALLOWED_UPDATE_COLS = frozenset(
    {
        "status",
        "attempts",
        "lease_token",
        "locked_until",
        "last_error_code",
        "started_at",
        "finished_at",
    }
)
_DISPATCH_DENIED_UPDATE_COLS = frozenset(
    {
        "id",
        "org_id",
        "type",
        "payload",
        "stage",
        "max_attempts",
        "run_after",
        "heartbeat_at",
        "dedupe_key",
        "created_at",
        "created_by",
    }
)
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
        pytest.fail("TEST_DATABASE_URL must be set to run T13 PostgreSQL security tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set for catalog/RLS/cleanup assertions.")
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
        worker_mode="off",
    )


def _cleanup_admin(*, org_ids: list[uuid.UUID], user_ids: list[uuid.UUID]) -> None:
    admin_engine = create_db_engine(_admin_url())
    try:
        with admin_engine.begin() as conn:
            if org_ids:
                conn.execute(delete(Job).where(Job.org_id.in_(org_ids)))
                conn.execute(delete(Organization).where(Organization.id.in_(org_ids)))
            if user_ids:
                conn.execute(delete(User).where(User.id.in_(user_ids)))
    finally:
        admin_engine.dispose()


def _register_owner(
    engine: Engine,
    settings: Settings,
    label: str,
) -> tuple[uuid.UUID, uuid.UUID, str]:
    issued = identity_service.register_user(
        engine,
        settings,
        email=f"t13.{label}.{uuid.uuid4().hex[:10]}@example.com",
        display_name=f"T13 {label}",
        password=_PW,
    )
    assert issued.body.active_org_id is not None
    return issued.body.active_org_id, issued.body.user.id, issued.raw_session_token


def _assert_pg_constraint(
    exc_info: pytest.ExceptionInfo[IntegrityError],
    expected_type: type[BaseException],
    constraint: str,
) -> None:
    orig = exc_info.value.orig
    assert isinstance(orig, expected_type), f"Expected {expected_type.__name__}, got {orig!r}"
    diag = getattr(orig, "diag", None)
    assert getattr(diag, "constraint_name", None) == constraint


def test_t13_catalog_schema_privileges_and_definer_function() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    try:
        verify_runtime_role(app_engine)
        with admin_engine.connect() as conn:
            owner = conn.execute(
                text(
                    "SELECT pg_get_userbyid(c.relowner) "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = 'jobs'"
                )
            ).scalar_one()
            assert owner == "licentra_owner"

            enabled, forced = conn.execute(
                text(
                    "SELECT c.relrowsecurity, c.relforcerowsecurity "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relname = 'jobs'"
                )
            ).one()
            assert enabled is True
            assert forced is True

            policies = {
                str(name): (str(cmd), tuple(sorted(str(r) for r in roles)))
                for name, cmd, roles in conn.execute(
                    text(
                        "SELECT policyname, cmd, roles "
                        "FROM pg_policies WHERE schemaname = 'public' AND tablename = 'jobs'"
                    )
                ).all()
            }
            assert policies == {
                "tenant": ("ALL", ("public",)),
                "dispatch_select": ("SELECT", ("licentra_dispatch",)),
                "dispatch_update": ("UPDATE", ("licentra_dispatch",)),
            }

            public_privs = conn.execute(
                text(
                    "SELECT acl.privilege_type "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner)))"
                    " AS acl "
                    "WHERE n.nspname = 'public' AND c.relname = 'jobs' AND acl.grantee = 0"
                )
            ).all()
            assert public_privs == []

            app_privs = conn.execute(
                text(
                    "SELECT "
                    "has_table_privilege('licentra_app', 'public.jobs', 'SELECT'), "
                    "has_table_privilege('licentra_app', 'public.jobs', 'INSERT'), "
                    "has_table_privilege('licentra_app', 'public.jobs', 'UPDATE'), "
                    "has_table_privilege('licentra_app', 'public.jobs', 'DELETE'), "
                    "has_table_privilege('licentra_app', 'public.jobs', 'TRUNCATE'), "
                    "has_table_privilege('licentra_app', 'public.jobs', 'REFERENCES'), "
                    "has_table_privilege('licentra_app', 'public.jobs', 'TRIGGER')"
                )
            ).one()
            assert tuple(app_privs) == _EXPECTED_APP_PRIVS

            dispatch_tbl_privs = conn.execute(
                text(
                    "SELECT "
                    "has_table_privilege('licentra_dispatch', 'public.jobs', 'SELECT'), "
                    "has_table_privilege('licentra_dispatch', 'public.jobs', 'INSERT'), "
                    "has_table_privilege('licentra_dispatch', 'public.jobs', 'UPDATE'), "
                    "has_table_privilege('licentra_dispatch', 'public.jobs', 'DELETE'), "
                    "has_table_privilege('licentra_dispatch', 'public.jobs', 'TRUNCATE')"
                )
            ).one()
            assert tuple(dispatch_tbl_privs) == (True, False, False, False, False)

            # Verify exact column-level UPDATE privileges for licentra_dispatch.
            all_cols = {
                str(r)
                for r in conn.execute(
                    text(
                        "SELECT a.attname FROM pg_attribute a "
                        "JOIN pg_class c ON c.oid = a.attrelid "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relname = 'jobs' "
                        "AND a.attnum > 0 AND NOT a.attisdropped"
                    )
                )
                .scalars()
                .all()
            }
            assert all_cols == _DISPATCH_ALLOWED_UPDATE_COLS | _DISPATCH_DENIED_UPDATE_COLS
            for col in _DISPATCH_ALLOWED_UPDATE_COLS:
                allowed = conn.execute(
                    text(
                        "SELECT has_column_privilege("
                        "'licentra_dispatch', 'public.jobs', :col, 'UPDATE')"
                    ),
                    {"col": col},
                ).scalar_one()
                assert allowed is True, f"Expected UPDATE grant on jobs.{col}"
            for col in _DISPATCH_DENIED_UPDATE_COLS:
                denied = conn.execute(
                    text(
                        "SELECT has_column_privilege("
                        "'licentra_dispatch', 'public.jobs', :col, 'UPDATE')"
                    ),
                    {"col": col},
                ).scalar_one()
                assert denied is False, f"Unexpected UPDATE grant on jobs.{col}"

            # Verify indexes exist.
            indexes = {
                str(r)
                for r in conn.execute(
                    text(
                        "SELECT indexname FROM pg_indexes "
                        "WHERE schemaname = 'public' AND tablename = 'jobs'"
                    )
                )
                .scalars()
                .all()
            }
            assert {
                "ix_jobs_status_run_after",
                "uq_jobs_org_dedupe_active",
                "ix_jobs_running_locked_until",
            }.issubset(indexes)

            # Verify claim_next_job SECURITY DEFINER metadata and EXECUTE grants.
            fn_owner, prosecdef, proconfig = conn.execute(
                text(
                    "SELECT pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig "
                    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'public' AND p.proname = 'claim_next_job'"
                )
            ).one()
            assert fn_owner == "licentra_dispatch"
            assert prosecdef is True
            assert "search_path=pg_catalog, pg_temp" in list(proconfig or ())

            acl_rows = conn.execute(
                text(
                    "SELECT COALESCE(grantee.rolname, 'PUBLIC'), "
                    "grantor.rolname, acl.privilege_type "
                    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner)))"
                    " AS acl "
                    "LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee "
                    "JOIN pg_roles grantor ON grantor.oid = acl.grantor "
                    "WHERE n.nspname = 'public' AND p.proname = 'claim_next_job'"
                )
            ).all()
            assert [r for r in acl_rows if r[0] == "PUBLIC" and r[2] == "EXECUTE"] == []
            assert [(str(r[1]), str(r[2])) for r in acl_rows if r[0] == "licentra_app"] == [
                ("licentra_dispatch", "EXECUTE")
            ]

            assert (
                conn.execute(
                    text("SELECT has_schema_privilege('licentra_dispatch', 'public', 'CREATE')")
                ).scalar_one()
                is False
            )
            leftover = conn.execute(
                text(
                    "SELECT COUNT(*) FROM pg_auth_members m "
                    "JOIN pg_roles r ON r.oid = m.roleid "
                    "JOIN pg_roles mem ON mem.oid = m.member "
                    "WHERE r.rolname = 'licentra_dispatch' AND mem.rolname = 'licentra_owner'"
                )
            ).scalar_one()
            assert int(leftover) == 0

        # Invalid p_lease_seconds rejected with SQLSTATE 22023.
        for bad_lease in (0, 3601):
            with app_engine.begin() as conn, pytest.raises(DBAPIError) as exc_info:
                conn.execute(
                    text("SELECT * FROM public.claim_next_job(:secs)"),
                    {"secs": bad_lease},
                )
            assert isinstance(exc_info.value.orig, InvalidParameterValue)
    finally:
        app_engine.dispose()
        admin_engine.dispose()


def test_t13_forced_rls_tenant_isolation_and_dispatch_restrictions() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, _tok_a = _register_owner(app_engine, settings, "rls-a")
        org_b, user_b, _tok_b = _register_owner(app_engine, settings, "rls-b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            job_a = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                payload={"document_id": str(uuid.uuid4())},
                created_by=user_a,
            ).job_id
            job_a_done = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                created_by=user_a,
            ).job_id
            conn.execute(
                update(Job)
                .where(Job.id == job_a_done)
                .values(status=JobStatus.SUCCEEDED.value, finished_at=datetime.now(UTC))
            )
            now_done = datetime.now(UTC)
            job_a_failed = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                created_by=user_a,
            ).job_id
            conn.execute(
                update(Job)
                .where(Job.id == job_a_failed)
                .values(
                    status=JobStatus.FAILED.value,
                    attempts=1,
                    max_attempts=4,
                    last_error_code="handler_error",
                    finished_at=now_done,
                )
            )
            job_a_failed_max_other_err = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                created_by=user_a,
            ).job_id
            conn.execute(
                update(Job)
                .where(Job.id == job_a_failed_max_other_err)
                .values(
                    status=JobStatus.FAILED.value,
                    attempts=4,
                    max_attempts=4,
                    last_error_code="handler_error",
                    finished_at=now_done,
                )
            )
            job_a_failed_d6_code_low_attempts = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                created_by=user_a,
            ).job_id
            conn.execute(
                update(Job)
                .where(Job.id == job_a_failed_d6_code_low_attempts)
                .values(
                    status=JobStatus.FAILED.value,
                    attempts=1,
                    max_attempts=4,
                    last_error_code=LEASE_EXPIRED_MAX_ATTEMPTS_CODE,
                    finished_at=now_done,
                )
            )
            job_a_cancelled = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                created_by=user_a,
            ).job_id
            conn.execute(
                update(Job)
                .where(Job.id == job_a_cancelled)
                .values(status=JobStatus.CANCELLED.value, finished_at=now_done)
            )

        with tenant_begin(app_engine, org_id=org_b, user_id=user_b) as conn:
            job_b = queue.enqueue_job(
                conn,
                org_id=org_b,
                job_type="process_document",
                created_by=user_b,
            ).job_id

        # Missing context: 0 rows on SELECT and RLS rejection on INSERT.
        with tenant_connect(app_engine, org_id=None, user_id=None) as conn:
            assert conn.execute(select(func.count(Job.id))).scalar_one() == 0
        with (
            tenant_begin(app_engine, org_id=None, user_id=None) as conn,
            pytest.raises(ProgrammingError) as ins_exc,
        ):
            conn.execute(insert(Job).values(id=uuid.uuid4(), org_id=org_a, type="x"))
        assert isinstance(ins_exc.value.orig, InsufficientPrivilege)
        assert "row-level security policy" in str(ins_exc.value.orig).lower()

        # Org A cannot read/update org B or insert with org_id=org_b; no DELETE grant.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            assert conn.execute(select(Job.id).where(Job.id == job_b)).one_or_none() is None
            assert (
                conn.execute(
                    update(Job).where(Job.id == job_b).values(last_error_code="hijack")
                ).rowcount
                == 0
            )
        with (
            tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn,
            pytest.raises(ProgrammingError) as x_exc,
        ):
            conn.execute(insert(Job).values(id=uuid.uuid4(), org_id=org_b, type="x"))
        assert isinstance(x_exc.value.orig, InsufficientPrivilege)
        assert "row-level security policy" in str(x_exc.value.orig).lower()

        with (
            tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn,
            pytest.raises(ProgrammingError) as del_exc,
        ):
            conn.execute(delete(Job).where(Job.id == job_a))
        assert isinstance(del_exc.value.orig, InsufficientPrivilege)

        # Under licentra_dispatch: non-D6 terminal rows remain hidden.
        with admin_engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE licentra_dispatch"))
            visible = set(conn.execute(select(Job.id)).scalars().all())
            assert {job_a, job_b}.issubset(visible)
            assert job_a_done not in visible
            assert job_a_failed not in visible
            assert job_a_failed_max_other_err not in visible
            assert job_a_failed_d6_code_low_attempts not in visible
            assert job_a_cancelled not in visible

        # Under licentra_dispatch: column/DELETE grants deny non-granted mutations.
        for grant_denied_sql in (
            update(Job).where(Job.id == job_a).values(org_id=org_b),
            update(Job).where(Job.id == job_a).values(payload={"tampered": True}),
            delete(Job).where(Job.id == job_a),
        ):
            with admin_engine.begin() as conn, pytest.raises(ProgrammingError) as d_exc:
                conn.execute(text("SET LOCAL ROLE licentra_dispatch"))
                conn.execute(grant_denied_sql)
            assert isinstance(d_exc.value.orig, InsufficientPrivilege)

        # Under licentra_dispatch: forbidden status transition is rejected by RLS WITH CHECK.
        with admin_engine.begin() as conn, pytest.raises(ProgrammingError) as rls_exc:
            conn.execute(text("SET LOCAL ROLE licentra_dispatch"))
            conn.execute(
                update(Job).where(Job.id == job_a).values(status=JobStatus.SUCCEEDED.value)
            )
        assert isinstance(rls_exc.value.orig, InsufficientPrivilege)
        assert "row-level security policy" in str(rls_exc.value.orig).lower()
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t13_concurrent_skip_locked_claiming() -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, _tok_a = _register_owner(app_engine, settings, "conc")
        org_ids.append(org_a)
        user_ids.append(user_a)

        # Part 1: Deterministic SKIP LOCKED contention proof.
        lock_base = datetime.now(UTC) - timedelta(seconds=60)
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            j1 = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                payload={"role": "locked"},
                created_by=user_a,
                run_after=lock_base,
            ).job_id
            j2 = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                payload={"role": "unlocked"},
                created_by=user_a,
                run_after=lock_base + timedelta(milliseconds=10),
            ).job_id

        # Keep skip_pool outside lock_conn so lock_conn releases j1 before executor shutdown.
        with (
            ThreadPoolExecutor(max_workers=1) as skip_pool,
            tenant_begin(app_engine, org_id=org_a, user_id=user_a) as lock_conn,
        ):
            locked = lock_conn.execute(
                select(Job.id).where(Job.id == j1).with_for_update()
            ).scalar_one()
            assert locked == j1
            # Connection 2 must skip locked j1 and claim j2 without waiting on connection 1.
            skipped_claim = skip_pool.submit(
                queue.claim_next_job,
                app_engine,
                lease_seconds=120,
            ).result(timeout=5.0)
            assert skipped_claim is not None
            assert skipped_claim.id == j2
            assert skipped_claim.attempts == 1

        # After connection 1 releases the lock, j1 becomes claimable immediately.
        reclaimed_j1 = queue.claim_next_job(app_engine, lease_seconds=120)
        assert reclaimed_j1 is not None
        assert reclaimed_j1.id == j1
        assert reclaimed_j1.attempts == 1

        # Part 2: Two-worker barrier-based concurrent drain stress test.
        past = datetime.now(UTC) - timedelta(seconds=10)
        seeded_ids: set[uuid.UUID] = set()
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            for i in range(6):
                res = queue.enqueue_job(
                    conn,
                    org_id=org_a,
                    job_type="process_document",
                    payload={"idx": i},
                    created_by=user_a,
                    run_after=past + timedelta(milliseconds=i),
                )
                seeded_ids.add(res.job_id)

        barrier = threading.Barrier(2)

        def _claim_all() -> list[tuple[uuid.UUID, uuid.UUID, int]]:
            barrier.wait(timeout=5.0)
            claimed_here: list[tuple[uuid.UUID, uuid.UUID, int]] = []
            while True:
                job = queue.claim_next_job(app_engine, lease_seconds=120)
                if job is None:
                    break
                claimed_here.append((job.id, job.lease_token, job.attempts))
            return claimed_here

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_claim_all)
            f2 = pool.submit(_claim_all)
            r1 = f1.result(timeout=15.0)
            r2 = f2.result(timeout=15.0)

        combined = r1 + r2
        claimed_ids = [item[0] for item in combined]
        lease_tokens = [item[1] for item in combined]
        assert len(claimed_ids) == len(set(claimed_ids))
        assert set(claimed_ids) == seeded_ids
        assert len(lease_tokens) == len(set(lease_tokens))
        assert all(attempts == 1 for _, _, attempts in combined)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t13_expired_lease_recovery_and_d6_max_attempt_failure() -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, _tok_a = _register_owner(app_engine, settings, "d6")
        org_ids.append(org_a)
        user_ids.append(user_a)

        now = datetime.now(UTC)
        old_token = uuid.uuid4()
        old_started = now - timedelta(minutes=10)
        expired_past = now - timedelta(seconds=30)

        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            # 1. Expired running job at max_attempts -> D6 must fail it and continue.
            d6_id = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                created_by=user_a,
                run_after=expired_past - timedelta(seconds=30),
            ).job_id
            conn.execute(
                update(Job)
                .where(Job.id == d6_id)
                .values(
                    status=JobStatus.RUNNING.value,
                    attempts=4,
                    max_attempts=4,
                    lease_token=old_token,
                    locked_until=expired_past,
                    started_at=old_started,
                )
            )
            # 2. Defensive queued job already at max_attempts -> max_attempts_exceeded.
            qmax_id = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                created_by=user_a,
                run_after=expired_past - timedelta(seconds=20),
            ).job_id
            conn.execute(update(Job).where(Job.id == qmax_id).values(attempts=4, max_attempts=4))
            # 3. Expired running job below max_attempts -> reclaimed with preserved started_at.
            reclaim_id = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                created_by=user_a,
                run_after=expired_past - timedelta(seconds=10),
            ).job_id
            conn.execute(
                update(Job)
                .where(Job.id == reclaim_id)
                .values(
                    status=JobStatus.RUNNING.value,
                    attempts=1,
                    max_attempts=4,
                    lease_token=old_token,
                    locked_until=expired_past,
                    started_at=old_started,
                )
            )

        # Single claim call fails both maxed rows (no RETURNING error) and claims reclaim_id.
        claimed = queue.claim_next_job(app_engine, lease_seconds=120)
        assert claimed is not None
        assert claimed.id == reclaim_id
        assert claimed.attempts == 2
        assert claimed.lease_token != old_token

        with tenant_connect(app_engine, org_id=org_a, user_id=user_a) as conn:
            d6_status, d6_tok, d6_lock, d6_err, d6_fin = conn.execute(
                select(
                    Job.status,
                    Job.lease_token,
                    Job.locked_until,
                    Job.last_error_code,
                    Job.finished_at,
                ).where(Job.id == d6_id)
            ).one()
            assert d6_status == JobStatus.FAILED.value
            assert d6_tok is None
            assert d6_lock is None
            assert d6_err == LEASE_EXPIRED_MAX_ATTEMPTS_CODE
            assert d6_fin is not None

            qmax_status, qmax_err, qmax_fin = conn.execute(
                select(Job.status, Job.last_error_code, Job.finished_at).where(Job.id == qmax_id)
            ).one()
            assert qmax_status == JobStatus.FAILED.value
            assert qmax_err == "max_attempts_exceeded"
            assert qmax_fin is not None

            rec_started = conn.execute(
                select(Job.started_at).where(Job.id == reclaim_id)
            ).scalar_one()
            assert rec_started == old_started

        # Under licentra_dispatch: D6-generated failed jobs remain visible via narrow policy.
        with admin_engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE licentra_dispatch"))
            dispatch_visible = set(conn.execute(select(Job.id)).scalars().all())
            assert {d6_id, qmax_id, reclaim_id}.issubset(dispatch_visible)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()
        admin_engine.dispose()


def test_t13_lease_fencing_heartbeat_retry_and_savepoint_dedupe() -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, _tok_a = _register_owner(app_engine, settings, "fence")
        org_ids.append(org_a)
        user_ids.append(user_a)

        # SAVEPOINT dedupe + unrelated IntegrityError re-raise on real PostgreSQL.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            first = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                dedupe_key="doc:dedupe-1",
                created_by=user_a,
            )
            second = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                dedupe_key="doc:dedupe-1",
                created_by=user_a,
            )
            assert first.created is True
            assert second.created is False
            assert second.job_id == first.job_id

            # Unrelated FK violation must NOT be swallowed as a dedupe conflict.
            with pytest.raises(IntegrityError) as fk_exc:
                queue.enqueue_job(
                    conn,
                    org_id=org_a,
                    job_type="process_document",
                    dedupe_key="doc:dedupe-fk-invalid",
                    created_by=uuid.uuid4(),
                )
            _assert_pg_constraint(fk_exc, ForeignKeyViolation, "fk_jobs_created_by_users")

            # Unrelated CHECK violation (blank type via raw insert) also enforced.
            with pytest.raises(IntegrityError) as ck_exc, conn.begin_nested():
                conn.execute(insert(Job).values(id=uuid.uuid4(), org_id=org_a, type="   "))
            _assert_pg_constraint(ck_exc, CheckViolation, "ck_jobs_type_non_blank")

            # Enclosing transaction remains healthy after savepoint rollback.
            with pytest.raises(IntegrityError) as uq_exc, conn.begin_nested():
                conn.execute(
                    insert(Job).values(
                        id=uuid.uuid4(),
                        org_id=org_a,
                        type="process_document",
                        dedupe_key="doc:dedupe-1",
                    )
                )
            _assert_pg_constraint(uq_exc, UniqueViolation, "uq_jobs_org_dedupe_active")

        claimed = queue.claim_next_job(app_engine, lease_seconds=120)
        assert claimed is not None
        assert claimed.id == first.job_id
        wrong_token = uuid.uuid4()

        # Wrong lease token rejected on all mutators without altering row.
        assert (
            queue.heartbeat_job(
                app_engine,
                org_id=org_a,
                job_id=claimed.id,
                lease_token=wrong_token,
            )
            is False
        )
        with pytest.raises(LeaseLostError):
            queue.advance_job_stage(
                app_engine,
                org_id=org_a,
                job_id=claimed.id,
                lease_token=wrong_token,
                stage=JobStage.TEXT,
            )
        with pytest.raises(LeaseLostError):
            queue.complete_job(
                app_engine,
                org_id=org_a,
                job_id=claimed.id,
                lease_token=wrong_token,
            )
        with pytest.raises(LeaseLostError):
            queue.fail_or_retry_job(
                app_engine,
                org_id=org_a,
                job_id=claimed.id,
                lease_token=wrong_token,
                attempts=claimed.attempts,
                max_attempts=claimed.max_attempts,
                error_code="stale",
            )

        # Valid token: heartbeat, stage, transient retry -> queued with future run_after.
        assert (
            queue.heartbeat_job(
                app_engine,
                org_id=org_a,
                job_id=claimed.id,
                lease_token=claimed.lease_token,
                lease_seconds=180,
            )
            is True
        )
        queue.advance_job_stage(
            app_engine,
            org_id=org_a,
            job_id=claimed.id,
            lease_token=claimed.lease_token,
            stage=JobStage.VALIDATE,
        )
        retried = queue.fail_or_retry_job(
            app_engine,
            org_id=org_a,
            job_id=claimed.id,
            lease_token=claimed.lease_token,
            attempts=claimed.attempts,
            max_attempts=claimed.max_attempts,
            error_code="transient_err",
            permanent=False,
            rng=random.Random(7),
        )
        assert retried is JobStatus.QUEUED

        # Re-make due and reclaim to complete.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            st, stg, hb, err, tok = conn.execute(
                select(
                    Job.status,
                    Job.stage,
                    Job.heartbeat_at,
                    Job.last_error_code,
                    Job.lease_token,
                ).where(Job.id == claimed.id)
            ).one()
            assert (st, stg, err, tok) == (
                JobStatus.QUEUED.value,
                JobStage.VALIDATE.value,
                "transient_err",
                None,
            )
            assert hb is not None
            conn.execute(
                update(Job)
                .where(Job.id == claimed.id)
                .values(run_after=datetime.now(UTC) - timedelta(seconds=1))
            )

        claimed2 = queue.claim_next_job(app_engine, lease_seconds=120)
        assert claimed2 is not None
        assert claimed2.id == claimed.id
        assert claimed2.attempts == 2
        queue.complete_job(
            app_engine,
            org_id=org_a,
            job_id=claimed2.id,
            lease_token=claimed2.lease_token,
        )

        # Once terminal, the same dedupe_key can be enqueued again.
        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            third = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                dedupe_key="doc:dedupe-1",
                created_by=user_a,
            )
            assert third.created is True
            assert third.job_id != first.job_id
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t13_get_job_api_tenant_isolation_and_redaction() -> None:
    app_engine = create_db_engine(_app_url())
    settings = _make_settings()
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, tok_a = _register_owner(app_engine, settings, "api-a")
        org_b, user_b, tok_b = _register_owner(app_engine, settings, "api-b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        with tenant_begin(app_engine, org_id=org_a, user_id=user_a) as conn:
            job_a = queue.enqueue_job(
                conn,
                org_id=org_a,
                job_type="process_document",
                payload={"secret_sentinel": "DO_NOT_EXPOSE"},
                dedupe_key="secret-dedupe-key",
                created_by=user_a,
            ).job_id

        app = create_app(settings=settings, engine=app_engine, startup_check=lambda _e: None)
        headers = {"X-Proxy-Secret": _PROXY_SECRET}
        with TestClient(app, base_url=_ORIGIN) as client:
            unauth = client.get(f"/api/v1/jobs/{job_a}", headers=headers)
            assert unauth.status_code == 401
            assert unauth.headers["content-type"].startswith(PROBLEM_JSON_MEDIA_TYPE)

            client.cookies.set(SESSION_COOKIE_NAME, tok_a)
            ok = client.get(f"/api/v1/jobs/{job_a}", headers=headers)
            assert ok.status_code == 200
            body = ok.json()
            assert body["id"] == str(job_a)
            assert body["org_id"] == str(org_a)
            assert body["status"] == "queued"
            assert body["stage"] is None
            for forbidden in (
                "lease_token",
                "payload",
                "dedupe_key",
                "locked_until",
                "heartbeat_at",
            ):
                assert forbidden not in body
            assert "DO_NOT_EXPOSE" not in ok.text
            assert "secret-dedupe-key" not in ok.text

            client.cookies.set(SESSION_COOKIE_NAME, tok_b)
            cross = client.get(f"/api/v1/jobs/{job_a}", headers=headers)
            assert cross.status_code == 404
            assert cross.json()["code"] == "job_not_found"

            missing = client.get(f"/api/v1/jobs/{uuid.uuid4()}", headers=headers)
            assert missing.status_code == 404
            assert missing.json()["code"] == "job_not_found"
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        app_engine.dispose()


def test_t13_pool_size_one_context_reset_and_sequential_job_isolation() -> None:
    pooled = create_engine(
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
        org_a, user_a, _tok_a = _register_owner(pooled, settings, "pool-a")
        org_b, user_b, _tok_b = _register_owner(pooled, settings, "pool-b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])

        with tenant_begin(pooled, org_id=org_a, user_id=user_a) as conn:
            job_a = queue.enqueue_job(conn, org_id=org_a, job_type="a", created_by=user_a).job_id
        with tenant_begin(pooled, org_id=org_b, user_id=user_b) as conn:
            job_b = queue.enqueue_job(conn, org_id=org_b, job_type="b", created_by=user_b).job_id

        def _assert_reset(expected_pid: int) -> None:
            # Plain connection + transaction: no tenant_connect() or set_config() calls.
            with pooled.connect() as conn:
                with conn.begin():
                    pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
                    ctx_org = conn.execute(
                        text("SELECT current_setting('app.org_id', true)")
                    ).scalar_one()
                    ctx_user = conn.execute(
                        text("SELECT current_setting('app.user_id', true)")
                    ).scalar_one()
                    count = int(conn.execute(select(func.count(Job.id))).scalar_one())
            assert pid == expected_pid
            assert ctx_org in ("", None)
            assert ctx_user in ("", None)
            assert count == 0

        # Commit path (org A).
        with tenant_begin(pooled, org_id=org_a, user_id=user_a) as conn:
            pid = int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert queue.get_job_by_id(conn, org_id=org_a, job_id=job_a) is not None
            assert queue.get_job_by_id(conn, org_id=org_b, job_id=job_b) is None
        _assert_reset(pid)

        # Sequential org B on same backend connection sees only org B.
        with tenant_connect(pooled, org_id=org_b, user_id=user_b) as conn:
            assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
            assert queue.get_job_by_id(conn, org_id=org_b, job_id=job_b) is not None
            assert queue.get_job_by_id(conn, org_id=org_a, job_id=job_a) is None
        _assert_reset(pid)

        # Rollback path via tenant_connect.
        with tenant_connect(pooled, org_id=org_a, user_id=user_a) as conn:
            assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
            assert conn.execute(select(func.count(Job.id))).scalar_one() == 1
        _assert_reset(pid)

        # Exception rollback path.
        with pytest.raises(RuntimeError, match="boom"):
            with tenant_begin(pooled, org_id=org_a, user_id=user_a) as conn:
                assert int(conn.execute(text("SELECT pg_backend_pid()")).scalar_one()) == pid
                assert conn.execute(select(func.count(Job.id))).scalar_one() == 1
                raise RuntimeError("boom")
        _assert_reset(pid)
    finally:
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
        pooled.dispose()
