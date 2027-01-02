import logging
import random
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from psycopg.errors import CheckViolation, UniqueViolation
from sqlalchemy.exc import IntegrityError

from app.jobs import queue
from app.jobs.schemas import (
    ClaimedJob,
    JobNotFoundError,
    JobStage,
    JobStatus,
    LeaseLostError,
    PermanentJobError,
    RetryableJobError,
)
from app.jobs.worker import EmbeddedJobWorker, JobContext


def _make_claimed_job(
    *,
    job_type: str = "process_document",
    attempts: int = 1,
    max_attempts: int = 4,
    payload: dict[str, Any] | None = None,
) -> ClaimedJob:
    now = datetime.now(UTC)
    return ClaimedJob(
        id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        type=job_type,
        payload=payload if payload is not None else {"document_id": str(uuid.uuid4())},
        stage=None,
        attempts=attempts,
        max_attempts=max_attempts,
        lease_token=uuid.uuid4(),
        locked_until=now + timedelta(seconds=120),
    )


def _mock_tenant_begin(rowcount: int = 1) -> tuple[MagicMock, MagicMock]:
    conn = MagicMock()
    result = MagicMock()
    result.rowcount = rowcount
    conn.execute.return_value = result

    @contextmanager
    def _cm(_engine: Any, *, org_id: Any = None, user_id: Any = None) -> Any:
        del org_id, user_id
        yield conn

    return conn, _cm  # type: ignore[return-value]


def test_compute_retry_delay_bounded_with_jitter() -> None:
    rng = random.Random(42)
    d1 = queue.compute_retry_delay_seconds(1, base_seconds=5.0, max_seconds=300.0, rng=rng)
    d2 = queue.compute_retry_delay_seconds(2, base_seconds=5.0, max_seconds=300.0, rng=rng)
    d10 = queue.compute_retry_delay_seconds(10, base_seconds=5.0, max_seconds=300.0, rng=rng)
    assert 2.5 <= d1 <= 5.0
    assert 5.0 <= d2 <= 10.0
    assert 150.0 <= d10 <= 300.0

    with pytest.raises(ValueError):
        queue.compute_retry_delay_seconds(0)
    with pytest.raises(ValueError):
        queue.compute_retry_delay_seconds(1, base_seconds=0.0)
    with pytest.raises(ValueError):
        queue.compute_retry_delay_seconds(1, base_seconds=10.0, max_seconds=5.0)


class _FakeDiag:
    def __init__(self, constraint_name: str | None) -> None:
        self.constraint_name = constraint_name


class _FakeUniqueViolation(UniqueViolation):
    def __init__(self, constraint_name: str | None, *, sqlstate: str = "23505") -> None:
        self._fake_diag = _FakeDiag(constraint_name)
        super().__init__("duplicate key")
        self.sqlstate = sqlstate

    @property
    def diag(self) -> Any:
        return self._fake_diag


def test_enqueue_job_dedupe_conflict_returns_existing() -> None:
    org_id = uuid.uuid4()
    existing_id = uuid.uuid4()
    conn = MagicMock()

    @contextmanager
    def _nested() -> Any:
        yield

    conn.begin_nested.side_effect = _nested
    select_result = MagicMock()
    select_result.scalar_one_or_none.return_value = existing_id
    conn.execute.side_effect = [
        IntegrityError("insert", {}, _FakeUniqueViolation("uq_jobs_org_dedupe_active")),
        select_result,
    ]

    result = queue.enqueue_job(
        conn,
        org_id=org_id,
        job_type="process_document",
        payload={"document_id": str(uuid.uuid4())},
        dedupe_key="doc:1",
    )
    assert result.job_id == existing_id
    assert result.created is False

    # Unrelated IntegrityError must re-raise even if a matching active row exists.
    unrelated_errors = [
        IntegrityError("insert", {}, _FakeUniqueViolation("uq_jobs_other_constraint")),
        IntegrityError(
            "insert",
            {},
            _FakeUniqueViolation("uq_jobs_org_dedupe_active", sqlstate="23514"),
        ),
        IntegrityError("insert", {}, CheckViolation("check failed")),
        IntegrityError("insert", {}, Exception("generic integrity error")),
    ]
    for err in unrelated_errors:
        conn.execute.reset_mock()
        conn.execute.side_effect = [err, select_result]
        with pytest.raises(IntegrityError):
            queue.enqueue_job(
                conn,
                org_id=org_id,
                job_type="process_document",
                payload={"document_id": str(uuid.uuid4())},
                dedupe_key="doc:1",
            )
        # Must not even execute the fallback lookup query.
        assert conn.execute.call_count == 1

    with pytest.raises(ValueError):
        queue.enqueue_job(conn, org_id=org_id, job_type="   ")
    with pytest.raises(ValueError):
        queue.enqueue_job(conn, org_id=org_id, job_type="t", dedupe_key="  ")
    with pytest.raises(ValueError):
        queue.enqueue_job(conn, org_id=org_id, job_type="t", max_attempts=0)


def test_claim_next_job_uses_short_transaction_and_maps_row() -> None:
    engine = MagicMock()
    conn = MagicMock()
    job_id = uuid.uuid4()
    org_id = uuid.uuid4()
    lease_token = uuid.uuid4()
    locked_until = datetime.now(UTC) + timedelta(seconds=120)
    doc_id = str(uuid.uuid4())

    row = (
        job_id,
        org_id,
        "process_document",
        {"document_id": doc_id},
        "validate",
        1,
        4,
        lease_token,
        locked_until,
    )
    execute_res = MagicMock()
    execute_res.one_or_none.return_value = row
    conn.execute.return_value = execute_res
    engine.begin.return_value.__enter__.return_value = conn

    claimed = queue.claim_next_job(engine, lease_seconds=120)
    assert claimed is not None
    assert claimed.id == job_id
    assert claimed.org_id == org_id
    assert claimed.type == "process_document"
    assert claimed.payload == {"document_id": doc_id}
    assert claimed.stage == "validate"
    assert claimed.attempts == 1
    assert claimed.max_attempts == 4
    assert claimed.lease_token == lease_token

    execute_res.one_or_none.return_value = None
    assert queue.claim_next_job(engine) is None

    with pytest.raises(ValueError):
        queue.claim_next_job(engine, lease_seconds=0)


def test_lease_fencing_on_heartbeat_stage_complete_and_failure() -> None:
    engine = MagicMock()
    job = _make_claimed_job(attempts=1, max_attempts=4)

    _conn_ok, cm_ok = _mock_tenant_begin(rowcount=1)
    _conn_lost, cm_lost = _mock_tenant_begin(rowcount=0)

    with patch("app.jobs.queue.tenant_begin", cm_ok):
        assert (
            queue.heartbeat_job(
                engine,
                org_id=job.org_id,
                job_id=job.id,
                lease_token=job.lease_token,
            )
            is True
        )
        queue.advance_job_stage(
            engine,
            org_id=job.org_id,
            job_id=job.id,
            lease_token=job.lease_token,
            stage=JobStage.VALIDATE,
        )
        queue.complete_job(
            engine,
            org_id=job.org_id,
            job_id=job.id,
            lease_token=job.lease_token,
        )
        status_retry = queue.fail_or_retry_job(
            engine,
            org_id=job.org_id,
            job_id=job.id,
            lease_token=job.lease_token,
            attempts=1,
            max_attempts=4,
            error_code="temp_err",
            permanent=False,
            rng=random.Random(1),
        )
        assert status_retry is JobStatus.QUEUED

        status_perm = queue.fail_or_retry_job(
            engine,
            org_id=job.org_id,
            job_id=job.id,
            lease_token=job.lease_token,
            attempts=1,
            max_attempts=4,
            error_code="bad_input",
            permanent=True,
        )
        assert status_perm is JobStatus.FAILED

        status_max = queue.fail_or_retry_job(
            engine,
            org_id=job.org_id,
            job_id=job.id,
            lease_token=job.lease_token,
            attempts=4,
            max_attempts=4,
            error_code="still_failing",
            permanent=False,
        )
        assert status_max is JobStatus.FAILED

    with patch("app.jobs.queue.tenant_begin", cm_lost):
        assert (
            queue.heartbeat_job(
                engine,
                org_id=job.org_id,
                job_id=job.id,
                lease_token=job.lease_token,
            )
            is False
        )
        with pytest.raises(LeaseLostError):
            queue.advance_job_stage(
                engine,
                org_id=job.org_id,
                job_id=job.id,
                lease_token=job.lease_token,
                stage=JobStage.TEXT,
            )
        with pytest.raises(LeaseLostError):
            queue.complete_job(
                engine,
                org_id=job.org_id,
                job_id=job.id,
                lease_token=job.lease_token,
            )
        with pytest.raises(LeaseLostError):
            queue.fail_or_retry_job(
                engine,
                org_id=job.org_id,
                job_id=job.id,
                lease_token=job.lease_token,
                attempts=1,
                max_attempts=4,
                error_code="temp_err",
            )


def test_worker_respects_worker_mode_and_shuts_down_cleanly() -> None:
    engine = MagicMock()
    for mode in ("off", "external"):
        worker = EmbeddedJobWorker(engine, {}, worker_mode=mode)
        assert worker.start() is False
        assert worker.is_running is False
        worker.stop(timeout=1.0)

    with patch("app.jobs.queue.claim_next_job", return_value=None):
        embedded = EmbeddedJobWorker(
            engine,
            {},
            worker_mode="embedded",
            idle_sleep_seconds=5.0,
        )
        assert embedded.start() is True
        assert embedded.is_running is True
        embedded.stop(timeout=2.0)
        assert embedded.is_running is False

    with pytest.raises(ValueError):
        EmbeddedJobWorker(
            engine,
            {},
            worker_mode="embedded",
            lease_seconds=10,
            heartbeat_seconds=10,
        )


def test_worker_error_outcomes_and_log_redaction(caplog: pytest.LogCaptureFixture) -> None:
    engine = MagicMock()
    secret_payload = {"document_id": "doc-secret-marker", "token": "TOP_SECRET_VALUE"}
    caplog.set_level(logging.INFO, logger="licentra.jobs.worker")

    # 1. Success path
    ok_job = _make_claimed_job(payload=secret_payload)
    handled = False

    def _ok_handler(ctx: JobContext) -> None:
        nonlocal handled
        handled = True
        assert ctx.job.id == ok_job.id

    worker_ok = EmbeddedJobWorker(engine, {"process_document": _ok_handler}, worker_mode="off")
    with (
        patch("app.jobs.queue.claim_next_job", return_value=ok_job),
        patch("app.jobs.queue.complete_job") as mock_complete,
        patch("app.jobs.queue.heartbeat_job", return_value=True),
    ):
        assert worker_ok.run_once() is True
    assert handled is True
    mock_complete.assert_called_once()
    assert str(ok_job.id) in caplog.text
    assert "TOP_SECRET_VALUE" not in caplog.text
    assert "doc-secret-marker" not in caplog.text

    # 2. Cross-tenant / missing record (JobNotFoundError) -> permanent failure
    nf_job = _make_claimed_job()

    def _nf_handler(_ctx: JobContext) -> None:
        raise JobNotFoundError()

    worker_nf = EmbeddedJobWorker(engine, {"process_document": _nf_handler}, worker_mode="off")
    with (
        patch("app.jobs.queue.claim_next_job", return_value=nf_job),
        patch("app.jobs.queue.fail_or_retry_job", return_value=JobStatus.FAILED) as mock_fail,
    ):
        assert worker_nf.run_once() is True
    assert mock_fail.call_args.kwargs["permanent"] is True
    assert mock_fail.call_args.kwargs["error_code"] == "not_found"

    # 3. Retryable error -> non-permanent retry
    rt_job = _make_claimed_job()

    def _rt_handler(_ctx: JobContext) -> None:
        raise RetryableJobError("storage_timeout")

    worker_rt = EmbeddedJobWorker(engine, {"process_document": _rt_handler}, worker_mode="off")
    with (
        patch("app.jobs.queue.claim_next_job", return_value=rt_job),
        patch("app.jobs.queue.fail_or_retry_job", return_value=JobStatus.QUEUED) as mock_retry,
    ):
        assert worker_rt.run_once() is True
    assert mock_retry.call_args.kwargs["permanent"] is False
    assert mock_retry.call_args.kwargs["error_code"] == "storage_timeout"

    # 4. Permanent error & unknown job type
    pm_job = _make_claimed_job(job_type="unknown_kind")
    worker_pm = EmbeddedJobWorker(engine, {}, worker_mode="off")
    with (
        patch("app.jobs.queue.claim_next_job", return_value=pm_job),
        patch("app.jobs.queue.fail_or_retry_job", return_value=JobStatus.FAILED) as mock_unk,
    ):
        assert worker_pm.run_once() is True
    assert mock_unk.call_args.kwargs["permanent"] is True
    assert mock_unk.call_args.kwargs["error_code"] == "unknown_job_type"

    def _perm_handler(_ctx: JobContext) -> None:
        raise PermanentJobError("invalid_payload")

    pm2_job = _make_claimed_job()
    worker_pm2 = EmbeddedJobWorker(engine, {"process_document": _perm_handler}, worker_mode="off")
    with (
        patch("app.jobs.queue.claim_next_job", return_value=pm2_job),
        patch("app.jobs.queue.fail_or_retry_job", return_value=JobStatus.FAILED) as mock_perm,
    ):
        assert worker_pm2.run_once() is True
    assert mock_perm.call_args.kwargs["permanent"] is True
    assert mock_perm.call_args.kwargs["error_code"] == "invalid_payload"

    # 5. Unexpected exception does not leak message and retries with handler_error
    ux_job = _make_claimed_job()

    def _boom_handler(_ctx: JobContext) -> None:
        raise RuntimeError("SENSITIVE_EXCEPTION_TEXT")

    worker_ux = EmbeddedJobWorker(engine, {"process_document": _boom_handler}, worker_mode="off")
    with (
        patch("app.jobs.queue.claim_next_job", return_value=ux_job),
        patch("app.jobs.queue.fail_or_retry_job", return_value=JobStatus.QUEUED) as mock_ux,
    ):
        assert worker_ux.run_once() is True
    assert mock_ux.call_args.kwargs["error_code"] == "handler_error"
    assert mock_ux.call_args.kwargs["permanent"] is False
    assert "SENSITIVE_EXCEPTION_TEXT" not in caplog.text


def test_worker_heartbeat_signals_lease_loss_and_prevents_overwrite() -> None:
    engine = MagicMock()
    job = _make_claimed_job()
    hb_checked = threading.Event()

    def _hb_false(*_args: Any, **_kwargs: Any) -> bool:
        hb_checked.set()
        return False

    def _slow_handler(ctx: JobContext) -> None:
        assert hb_checked.wait(timeout=2.0)
        deadline = time.monotonic() + 1.0
        while not ctx.lease_lost.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ctx.lease_lost.is_set()

    worker = EmbeddedJobWorker(
        engine,
        {"process_document": _slow_handler},
        worker_mode="off",
        lease_seconds=10,
        heartbeat_seconds=0.05,
    )
    with (
        patch("app.jobs.queue.claim_next_job", return_value=job),
        patch("app.jobs.queue.heartbeat_job", side_effect=_hb_false),
        patch("app.jobs.queue.complete_job") as mock_complete,
        patch("app.jobs.queue.fail_or_retry_job") as mock_fail,
    ):
        assert worker.run_once() is True

    # Neither completion nor failure overwrote the row after lease loss.
    mock_complete.assert_not_called()
    mock_fail.assert_not_called()


def test_worker_claim_error_log_is_sanitized_without_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = MagicMock()
    caplog.set_level(logging.ERROR, logger="licentra.jobs.worker")
    worker = EmbeddedJobWorker(
        engine,
        {},
        worker_mode="embedded",
        idle_sleep_seconds=0.05,
        error_sleep_seconds=0.05,
    )
    called = threading.Event()

    def _boom_claim(*_args: Any, **_kwargs: Any) -> Any:
        called.set()
        raise RuntimeError("SENSITIVE_DB_DRIVER_MESSAGE")

    with patch("app.jobs.queue.claim_next_job", side_effect=_boom_claim):
        assert worker.start() is True
        assert called.wait(timeout=2.0)
        worker.stop(timeout=2.0)

    records = [r for r in caplog.records if "worker_claim_error" in r.getMessage()]
    assert len(records) >= 1
    for record in records:
        assert record.exc_info is None
        assert "RuntimeError" in record.getMessage()
    assert "SENSITIVE_DB_DRIVER_MESSAGE" not in caplog.text


def test_worker_stops_heartbeat_before_terminal_writes() -> None:
    engine = MagicMock()
    hb_thread_name_prefix = "licentra-job-hb-"

    def _assert_no_hb_alive() -> None:
        alive = [t for t in threading.enumerate() if t.name.startswith(hb_thread_name_prefix)]
        assert alive == []

    # Success path: heartbeat stopped before complete_job.
    ok_job = _make_claimed_job()
    ok_worker = EmbeddedJobWorker(
        engine,
        {"process_document": lambda _ctx: None},
        worker_mode="off",
        lease_seconds=10,
        heartbeat_seconds=0.05,
    )
    with (
        patch("app.jobs.queue.claim_next_job", return_value=ok_job),
        patch("app.jobs.queue.heartbeat_job", return_value=True),
        patch(
            "app.jobs.queue.complete_job",
            side_effect=lambda *_a, **_kw: _assert_no_hb_alive(),
        ) as mock_complete,
    ):
        assert ok_worker.run_once() is True
    mock_complete.assert_called_once()

    # Exception path: heartbeat stopped before fail_or_retry_job.
    fail_job = _make_claimed_job()

    def _raise_retryable(_ctx: JobContext) -> None:
        raise RetryableJobError("transient")

    fail_worker = EmbeddedJobWorker(
        engine,
        {"process_document": _raise_retryable},
        worker_mode="off",
        lease_seconds=10,
        heartbeat_seconds=0.05,
    )

    def _fail_after_hb_check(*_a: Any, **_kw: Any) -> JobStatus:
        _assert_no_hb_alive()
        return JobStatus.QUEUED

    with (
        patch("app.jobs.queue.claim_next_job", return_value=fail_job),
        patch("app.jobs.queue.heartbeat_job", return_value=True),
        patch(
            "app.jobs.queue.fail_or_retry_job",
            side_effect=_fail_after_hb_check,
        ) as mock_fail,
    ):
        assert fail_worker.run_once() is True
    mock_fail.assert_called_once()


def test_worker_on_terminal_failure_fires_only_on_failed_and_sanitizes_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = MagicMock()
    calls: list[tuple[uuid.UUID, str]] = []

    def _hook(ctx: JobContext, error_code: str) -> None:
        calls.append((ctx.job.id, error_code))

    # 1. QUEUED retry -> hook MUST NOT fire.
    retry_job = _make_claimed_job(attempts=1, max_attempts=4)
    retry_worker = EmbeddedJobWorker(
        engine,
        {"process_document": lambda _ctx: (_ for _ in ()).throw(RuntimeError("boom"))},
        on_terminal_failure={"process_document": _hook},
        worker_mode="off",
        lease_seconds=10,
        heartbeat_seconds=1.0,
    )
    with (
        patch("app.jobs.queue.claim_next_job", return_value=retry_job),
        patch("app.jobs.queue.heartbeat_job", return_value=True),
        patch("app.jobs.queue.fail_or_retry_job", return_value=JobStatus.QUEUED),
    ):
        assert retry_worker.run_once() is True
    assert calls == []

    # 2. LeaseLostError on fail_or_retry_job -> hook MUST NOT fire.
    lost_job = _make_claimed_job(attempts=4, max_attempts=4)
    lost_worker = EmbeddedJobWorker(
        engine,
        {"process_document": lambda _ctx: (_ for _ in ()).throw(RuntimeError("boom"))},
        on_terminal_failure={"process_document": _hook},
        worker_mode="off",
        lease_seconds=10,
        heartbeat_seconds=1.0,
    )
    with (
        patch("app.jobs.queue.claim_next_job", return_value=lost_job),
        patch("app.jobs.queue.heartbeat_job", return_value=True),
        patch("app.jobs.queue.fail_or_retry_job", side_effect=LeaseLostError("lost")),
    ):
        assert lost_worker.run_once() is True
    assert calls == []

    # 3. Unexpected final exception returning JobStatus.FAILED -> hook MUST fire once.
    final_job = _make_claimed_job(attempts=4, max_attempts=4)
    final_worker = EmbeddedJobWorker(
        engine,
        {"process_document": lambda _ctx: (_ for _ in ()).throw(RuntimeError("SECRET_ERR"))},
        on_terminal_failure={"process_document": _hook},
        worker_mode="off",
        lease_seconds=10,
        heartbeat_seconds=1.0,
    )
    with (
        patch("app.jobs.queue.claim_next_job", return_value=final_job),
        patch("app.jobs.queue.heartbeat_job", return_value=True),
        patch("app.jobs.queue.fail_or_retry_job", return_value=JobStatus.FAILED),
    ):
        assert final_worker.run_once() is True
    assert calls == [(final_job.id, "handler_error")]

    # 4. Callback exception is caught and sanitized (no secret leakage, loop survives).
    def _bad_hook(_ctx: JobContext, _error_code: str) -> None:
        raise RuntimeError("SENSITIVE_HOOK_DETAIL")

    bad_hook_worker = EmbeddedJobWorker(
        engine,
        {"process_document": lambda _ctx: (_ for _ in ()).throw(RuntimeError("boom"))},
        on_terminal_failure={"process_document": _bad_hook},
        worker_mode="off",
        lease_seconds=10,
        heartbeat_seconds=1.0,
    )
    with (
        caplog.at_level(logging.ERROR, logger="licentra.jobs.worker"),
        patch("app.jobs.queue.claim_next_job", return_value=final_job),
        patch("app.jobs.queue.heartbeat_job", return_value=True),
        patch("app.jobs.queue.fail_or_retry_job", return_value=JobStatus.FAILED),
    ):
        assert bad_hook_worker.run_once() is True
    assert "job_terminal_failure_hook_error" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "SENSITIVE_HOOK_DETAIL" not in caplog.text
