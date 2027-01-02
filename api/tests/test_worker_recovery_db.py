"""Real PostgreSQL 17 worker recovery & terminal-failure consistency tests (M4-2).

Covers:
1. Real OS subprocess worker termination (SIGKILL/TerminateProcess) mid-job,
   deterministic lease expiration, recovery by a second real worker, single
   completed extraction result, and stale lease-token rejection.
2. Maximum-attempt expired lease (``lease_expired_max_attempts``) read-time
   consistency via ``GET /api/v1/documents/{document_id}`` (Option B-2).
3. Unexpected final handler exception (``handler_error``) persisting
   ``documents.processing_status='failed'`` via ``on_terminal_failure``.
4. Deterministic PostgreSQL lock-contention test proving a concurrent newer
   ``request_document_extraction`` cannot be overwritten by an older failure.
5. Tenant isolation and ``pool_size=1`` context reset after commit, rollback,
   and exception.

Note: named ``test_worker_recovery_db.py`` (not ``test_rights_*.py``) so CI's
DB-less ``rights_engine`` coverage step does not collect this suite.
"""

import hashlib
import os
import queue as stdlib_queue
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, QueuePool, create_engine, delete, select, text, update

from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.security import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME
from app.core.tenancy import tenant_begin
from app.jobs import queue as job_queue
from app.jobs.models import Job
from app.jobs.schemas import ClaimedJob, JobStage, LeaseLostError
from app.jobs.worker import EmbeddedJobWorker, JobContext
from app.main import create_app
from app.modules.agreements import repository as agreements_repo
from app.modules.agreements import service as agreements_service
from app.modules.agreements.models import Agreement, Document, DocumentPage, TextBlock
from app.modules.agreements.pdf_validate import ValidatedPdf
from app.modules.agreements.processor import (
    PROCESS_DOCUMENT_JOB_TYPE,
    build_process_document_handler,
    build_process_document_terminal_failure_handler,
    document_job_dedupe_key,
)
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
from tests.pdf_fixtures import make_clauses_fixture_pdf

pytestmark = pytest.mark.postgres

_PROXY_SECRET = "pg-rec-proxy-shared-secret"
_SECRET_KEY = "pg-rec-signing-secret-key-at-least-32"
_ORIGIN = "https://licentra-8w3.pages.dev"
_PW = "CorrectHorseBatteryStaple!42"
_API_DIR = Path(__file__).resolve().parents[1]

_SUBPROCESS_WORKER_CODE = """
import sys
from pathlib import Path
from app.core.db import create_db_engine
from app.jobs.worker import EmbeddedJobWorker, JobContext
from app.modules.agreements.processor import (
    PROCESS_DOCUMENT_JOB_TYPE,
    build_process_document_handler,
)
from app.storage.local import LocalStorageAdapter

db_url = sys.argv[1]
storage_root = Path(sys.argv[2])
claimed_info = {}

class _PausingStorage(LocalStorageAdapter):
    def get_bytes(self, key: str) -> bytes:
        # Runs strictly AFTER processor committed stage='validate' and
        # documents.processing_status='processing' with NO open DB transaction.
        sys.stdout.write(f"CLAIMED:{claimed_info['id']}:{claimed_info['token']}\\n")
        sys.stdout.flush()
        sys.stdin.readline()
        return super().get_bytes(key)

engine = create_db_engine(db_url)
storage = _PausingStorage(storage_root)
real_handler = build_process_document_handler(storage)

def _handler(ctx: JobContext) -> None:
    claimed_info["id"] = str(ctx.job.id)
    claimed_info["token"] = str(ctx.job.lease_token)
    real_handler(ctx)

worker = EmbeddedJobWorker(
    engine,
    {PROCESS_DOCUMENT_JOB_TYPE: _handler},
    worker_mode="embedded",
    lease_seconds=120,
    heartbeat_seconds=30,
)
try:
    worked = worker.run_once()
    sys.stdout.write(f"WORKED:{worked}\\n")
    sys.stdout.flush()
finally:
    engine.dispose()
"""


def _app_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set to run worker recovery PostgreSQL tests.")
    return url


def _admin_url() -> str:
    url = os.environ.get("TEST_ADMIN_DATABASE_URL", "").strip()
    if not url:
        pytest.fail("TEST_ADMIN_DATABASE_URL must be set for setup/cleanup assertions.")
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
                    TextBlock,
                    DocumentPage,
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
        email=f"rec.{label}.{uuid.uuid4().hex[:10]}@example.com",
        display_name=f"Rec {label}",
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


def _seed_uploaded_doc(
    app_engine: Engine,
    ctx: identity_service.ActiveOrgContext,
    storage: LocalStorageAdapter,
    label: str,
) -> tuple[uuid.UUID, uuid.UUID]:
    brand = catalog_service.create_brand(app_engine, ctx, BrandCreateRequest(name=f"Brand {label}"))
    creator = catalog_service.create_creator(
        app_engine, ctx, CreatorCreateRequest(name=f"Creator {label}")
    )
    campaign = catalog_service.create_campaign(
        app_engine, ctx, CampaignCreateRequest(brand_id=brand.id, name=f"Campaign {label}")
    )
    agr = agreements_service.create_agreement(
        app_engine,
        ctx,
        AgreementCreateRequest(
            brand_id=brand.id,
            creator_id=creator.id,
            campaign_id=campaign.id,
            title=f"Agreement {label}",
        ),
    )
    raw = make_clauses_fixture_pdf()
    pdf = ValidatedPdf(data=raw, sha256=hashlib.sha256(raw).hexdigest(), page_count=2)
    uploaded = agreements_service.upload_document(
        app_engine,
        ctx,
        storage,
        agreement_id=agr.id,
        kind=DocumentKind.BASE,
        validated_pdf=pdf,
        uploads_enabled=True,
    )
    return uploaded.id, uploaded.job_id


def _drain_stream(stream: Any, out: stdlib_queue.Queue[str | None]) -> None:
    try:
        for line in stream:
            out.put(line)
    finally:
        out.put(None)


def test_real_subprocess_kill_mid_job_recovers_cleanly(tmp_path: Path) -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings(tmp_path)
    storage = LocalStorageAdapter(tmp_path)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    proc: subprocess.Popen[str] | None = None
    stdout_q: stdlib_queue.Queue[str | None] = stdlib_queue.Queue()
    stderr_q: stdlib_queue.Queue[str | None] = stdlib_queue.Queue()
    stdout_t: threading.Thread | None = None
    stderr_t: threading.Thread | None = None
    try:
        org_a, user_a, ctx_a, _tok, _csrf = _register_owner(app_engine, settings, "kill")
        org_ids.append(org_a)
        user_ids.append(user_a)
        doc_id, job_id = _seed_uploaded_doc(app_engine, ctx_a, storage, "kill")

        # Launch real subprocess worker as licentra_app (MIGRATION_DATABASE_URL absent).
        child_env = {k: v for k, v in os.environ.items() if k.upper() != "MIGRATION_DATABASE_URL"}
        proc = subprocess.Popen(
            [sys.executable, "-u", "-c", _SUBPROCESS_WORKER_CODE, _app_url(), str(tmp_path)],
            cwd=str(_API_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=child_env,
        )
        stdout_t = threading.Thread(target=_drain_stream, args=(proc.stdout, stdout_q), daemon=True)
        stderr_t = threading.Thread(target=_drain_stream, args=(proc.stderr, stderr_q), daemon=True)
        stdout_t.start()
        stderr_t.start()

        claimed_line: str | None = None
        while True:
            item = stdout_q.get(timeout=20)
            if item is None:
                err_lines: list[str] = []
                while not stderr_q.empty():
                    e = stderr_q.get_nowait()
                    if e is not None:
                        err_lines.append(e)
                pytest.fail(
                    f"Worker subprocess exited before claiming job. stderr={''.join(err_lines)}"
                )
            if item.startswith("CLAIMED:"):
                claimed_line = item.strip()
                break

        _, claimed_job_str, killed_token_str = claimed_line.split(":", 2)
        assert uuid.UUID(claimed_job_str) == job_id
        killed_token = uuid.UUID(killed_token_str)

        # Verify committed running/processing state BEFORE terminating the subprocess.
        with admin_engine.connect() as conn:
            job_row = conn.execute(
                select(Job.status, Job.stage, Job.attempts, Job.lease_token).where(Job.id == job_id)
            ).one()
            assert job_row == ("running", "validate", 1, killed_token)
            doc_status = conn.execute(
                select(Document.processing_status).where(Document.id == doc_id)
            ).scalar_one()
            assert doc_status == "processing"

        # Terminate worker unexpectedly (SIGKILL on Linux, TerminateProcess on Windows).
        proc.kill()
        proc.wait(timeout=10)

        # Deterministically expire the dead worker's lease.
        with admin_engine.begin() as conn:
            conn.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(locked_until=text("now() - interval '1 second'"))
            )

        # Second real worker reclaims the expired lease and completes extraction once.
        recovery_worker = EmbeddedJobWorker(
            app_engine,
            {PROCESS_DOCUMENT_JOB_TYPE: build_process_document_handler(storage)},
            on_terminal_failure={
                PROCESS_DOCUMENT_JOB_TYPE: build_process_document_terminal_failure_handler()
            },
            worker_mode="embedded",
            lease_seconds=120,
            heartbeat_seconds=30,
        )
        assert recovery_worker.run_once() is True

        with admin_engine.connect() as conn:
            final_job = conn.execute(
                select(
                    Job.status,
                    Job.attempts,
                    Job.lease_token,
                    Job.locked_until,
                    Job.finished_at,
                ).where(Job.id == job_id)
            ).one()
            assert final_job[0] == "succeeded"
            assert final_job[1] == 2
            assert final_job[2] is None
            assert final_job[3] is None
            assert final_job[4] is not None

            final_doc_status = conn.execute(
                select(Document.processing_status).where(Document.id == doc_id)
            ).scalar_one()
            assert final_doc_status == "ready_for_review"

            pages = (
                conn.execute(
                    select(DocumentPage.page_no)
                    .where(DocumentPage.document_id == doc_id)
                    .order_by(DocumentPage.page_no)
                )
                .scalars()
                .all()
            )
            assert pages == [1, 2]

            block_keys = (
                conn.execute(select(TextBlock.block_key).where(TextBlock.document_id == doc_id))
                .scalars()
                .all()
            )
            assert len(block_keys) >= 3
            assert len(block_keys) == len(set(block_keys))

        # Stale lease token from killed worker cannot mutate stage or complete the job.
        with pytest.raises(LeaseLostError):
            job_queue.advance_job_stage(
                app_engine,
                org_id=org_a,
                job_id=job_id,
                lease_token=killed_token,
                stage=JobStage.SEGMENT,
            )
        with pytest.raises(LeaseLostError):
            job_queue.complete_job(
                app_engine,
                org_id=org_a,
                job_id=job_id,
                lease_token=killed_token,
            )
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
        if stdout_t is not None:
            stdout_t.join(timeout=5)
        if stderr_t is not None:
            stderr_t.join(timeout=5)
        app_engine.dispose()
        admin_engine.dispose()
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)


def test_lease_expired_max_attempts_reconciles_on_read_and_never_masks_newer_job(
    tmp_path: Path,
) -> None:
    app_engine = create_db_engine(_app_url())
    admin_engine = create_db_engine(_admin_url())
    settings = _make_settings(tmp_path)
    storage = LocalStorageAdapter(tmp_path)
    org_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []
    try:
        org_a, user_a, ctx_a, raw_tok, _csrf = _register_owner(app_engine, settings, "exp")
        org_b, user_b, ctx_b, _tok_b, _csrf_b = _register_owner(app_engine, settings, "exp-b")
        org_ids.extend([org_a, org_b])
        user_ids.extend([user_a, user_b])
        doc_id, job_id = _seed_uploaded_doc(app_engine, ctx_a, storage, "exp")

        # Drive job to running at attempts == max_attempts and expire its lease.
        with admin_engine.begin() as conn:
            conn.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(
                    status="running",
                    stage="text",
                    attempts=4,
                    max_attempts=4,
                    lease_token=uuid.uuid4(),
                    locked_until=text("now() - interval '1 second'"),
                )
            )
            conn.execute(
                update(Document).where(Document.id == doc_id).values(processing_status="processing")
            )

        assert job_queue.claim_next_job(app_engine, lease_seconds=60) is None

        with admin_engine.connect() as conn:
            j = conn.execute(
                select(
                    Job.status,
                    Job.last_error_code,
                    Job.lease_token,
                    Job.locked_until,
                    Job.finished_at,
                ).where(Job.id == job_id)
            ).one()
            assert j[0] == "failed"
            assert j[1] == "lease_expired_max_attempts"
            assert j[2] is None
            assert j[3] is None
            assert j[4] is not None

        # GET /api/v1/documents/{id} reconciles to 'failed' (Option B-2); org B gets 404.
        app = create_app(settings=settings, engine=app_engine, startup_check=lambda _: None)
        with TestClient(app, base_url=_ORIGIN) as client:
            client.cookies.set(SESSION_COOKIE_NAME, raw_tok)
            client.cookies.set(CSRF_COOKIE_NAME, "ignored-for-get")
            resp = client.get(
                f"/api/v1/documents/{doc_id}",
                headers={"X-Proxy-Secret": _PROXY_SECRET, "X-Client-IP": "198.51.100.1"},
            )
            assert resp.status_code == 200
            assert resp.json()["processing_status"] == "failed"

        # Cross-tenant get_document still fails closed.
        with pytest.raises(Exception) as exc_b:
            agreements_service.get_document(app_engine, ctx_b, document_id=doc_id)
        assert getattr(exc_b.value, "status_code", None) == 404

        # Re-queueing a newer job immediately restores visible status to 'uploaded'.
        requeue = agreements_service.request_document_extraction(
            app_engine, ctx_a, document_id=doc_id
        )
        assert requeue.created is True
        assert (
            agreements_service.get_document(
                app_engine, ctx_a, document_id=doc_id
            ).processing_status.value
            == "uploaded"
        )
    finally:
        app_engine.dispose()
        admin_engine.dispose()
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)


def test_unexpected_final_exception_persists_failed_and_serializes_with_requeue(
    tmp_path: Path,
) -> None:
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
        org_a, user_a, ctx_a, _tok, _csrf = _register_owner(app_engine, settings, "exc")
        org_ids.append(org_a)
        user_ids.append(user_a)
        doc_id, job_id = _seed_uploaded_doc(app_engine, ctx_a, storage, "exc")

        # 1. Retryable unexpected exception on attempt 1 -> job queued, doc NOT failed.
        def _boom(_ctx: JobContext) -> None:
            raise RuntimeError("unexpected_processor_crash")

        worker = EmbeddedJobWorker(
            app_engine,
            {PROCESS_DOCUMENT_JOB_TYPE: _boom},
            on_terminal_failure={
                PROCESS_DOCUMENT_JOB_TYPE: build_process_document_terminal_failure_handler()
            },
            worker_mode="embedded",
            lease_seconds=120,
            heartbeat_seconds=30,
        )
        assert worker.run_once() is True
        with admin_engine.connect() as conn:
            assert conn.execute(select(Job.status).where(Job.id == job_id)).scalar_one() == "queued"
            assert (
                conn.execute(
                    select(Document.processing_status).where(Document.id == doc_id)
                ).scalar_one()
                == "uploaded"
            )

        # 2. Final attempt unexpected exception -> job failed AND DB doc status failed.
        with admin_engine.begin() as conn:
            conn.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(attempts=3, max_attempts=4, run_after=text("now()"))
            )
            conn.execute(
                update(Document).where(Document.id == doc_id).values(processing_status="processing")
            )
        assert worker.run_once() is True
        with admin_engine.connect() as conn:
            j = conn.execute(
                select(Job.status, Job.last_error_code, Job.finished_at).where(Job.id == job_id)
            ).one()
            assert j[0] == "failed"
            assert j[1] == "handler_error"
            assert j[2] is not None
            assert (
                conn.execute(
                    select(Document.processing_status).where(Document.id == doc_id)
                ).scalar_one()
                == "failed"
            )

        # 3. Deterministic lock contention: T2 holds documents FOR UPDATE after inserting J2;
        #    T1 (stale terminal-failure hook for J1) blocks on PostgreSQL Lock until T2 commits,
        #    then sees J2 on its fresh READ COMMITTED snapshot and refuses to overwrite doc.
        with admin_engine.begin() as conn:
            conn.execute(
                update(Document).where(Document.id == doc_id).values(processing_status="processing")
            )

        t2_holds_lock = threading.Event()
        release_t2 = threading.Event()
        orig_update_status = agreements_repo.update_document_processing_status

        def _pause_after_requeue_update(
            conn: Any,
            *,
            org_id: uuid.UUID,
            document_id: uuid.UUID,
            processing_status: str,
        ) -> bool:
            ok = orig_update_status(
                conn,
                org_id=org_id,
                document_id=document_id,
                processing_status=processing_status,
            )
            if document_id == doc_id and processing_status == "uploaded":
                t2_holds_lock.set()
                assert release_t2.wait(timeout=10)
            return ok

        stale_ctx = JobContext(
            engine=app_engine,
            job=ClaimedJob(
                id=job_id,
                org_id=org_a,
                type=PROCESS_DOCUMENT_JOB_TYPE,
                payload={"document_id": str(doc_id)},
                stage=JobStage.TEXT,
                attempts=4,
                max_attempts=4,
                lease_token=uuid.uuid4(),
                locked_until=datetime.now(UTC),
            ),
            lease_lost=threading.Event(),
        )
        hook = build_process_document_terminal_failure_handler()
        t1_done = threading.Event()

        def _run_t2() -> uuid.UUID:
            res = agreements_service.request_document_extraction(
                app_engine, ctx_a, document_id=doc_id
            )
            return res.job_id

        def _run_t1() -> None:
            try:
                hook(stale_ctx, "handler_error")
            finally:
                t1_done.set()

        with patch.object(
            agreements_repo,
            "update_document_processing_status",
            side_effect=_pause_after_requeue_update,
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_t2 = pool.submit(_run_t2)
                assert t2_holds_lock.wait(timeout=10)
                f_t1 = pool.submit(_run_t1)

                # Wait until PostgreSQL reports T1 blocked on a Lock (never an arbitrary sleep).
                wait_ev = threading.Event()
                blocked_observed = False
                for _ in range(250):
                    if t1_done.is_set():
                        break
                    with admin_engine.connect() as conn:
                        waiting = conn.execute(
                            text(
                                "SELECT count(*) FROM pg_stat_activity "
                                "WHERE datname = current_database() "
                                "AND usename = 'licentra_app' "
                                "AND state = 'active' "
                                "AND wait_event_type = 'Lock'"
                            )
                        ).scalar_one()
                    if int(waiting) >= 1:
                        blocked_observed = True
                        break
                    wait_ev.wait(timeout=0.02)

                assert blocked_observed is True
                assert t1_done.is_set() is False
                release_t2.set()
                j2_id = f_t2.result(timeout=10)
                f_t1.result(timeout=10)

        with admin_engine.connect() as conn:
            assert (
                conn.execute(
                    select(Document.processing_status).where(Document.id == doc_id)
                ).scalar_one()
                == "uploaded"
            )
            assert conn.execute(select(Job.status).where(Job.id == j2_id)).scalar_one() == "queued"
            assert conn.execute(select(Job.status).where(Job.id == job_id)).scalar_one() == "failed"

        # 4. Pool-size-1 tenant context resets cleanly after commit, rollback, and exception.
        def _assert_reset(expected_pid: int) -> None:
            with pool1_engine.connect() as conn:
                assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == expected_pid
                assert conn.execute(
                    text("SELECT current_setting('app.org_id', true)")
                ).scalar_one() in ("", None)
                assert (
                    job_queue.get_latest_job_by_dedupe_key(
                        conn,
                        org_id=org_a,
                        job_type=PROCESS_DOCUMENT_JOB_TYPE,
                        dedupe_key=document_job_dedupe_key(doc_id),
                    )
                    is None
                )

        with tenant_begin(pool1_engine, org_id=org_a, user_id=user_a) as conn:
            pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert (
                job_queue.get_latest_job_by_dedupe_key(
                    conn,
                    org_id=org_a,
                    job_type=PROCESS_DOCUMENT_JOB_TYPE,
                    dedupe_key=document_job_dedupe_key(doc_id),
                )
                is not None
            )
        _assert_reset(pid)

        with tenant_begin(pool1_engine, org_id=org_a, user_id=user_a) as conn:
            assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid
            conn.rollback()
        _assert_reset(pid)

        with pytest.raises(RuntimeError, match="forced_pool_reset"):
            with tenant_begin(pool1_engine, org_id=org_a, user_id=user_a) as conn:
                assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid
                raise RuntimeError("forced_pool_reset")
        _assert_reset(pid)
    finally:
        app_engine.dispose()
        pool1_engine.dispose()
        admin_engine.dispose()
        _cleanup_admin(org_ids=org_ids, user_ids=user_ids)
