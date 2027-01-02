"""Single-threaded embedded PostgreSQL job worker respecting WORKER_MODE."""

import logging
import random
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from sqlalchemy import Engine

from app.core.config import WorkerMode
from app.jobs import queue
from app.jobs.schemas import (
    DEFAULT_HEARTBEAT_SECONDS,
    DEFAULT_LEASE_SECONDS,
    ClaimedJob,
    JobNotFoundError,
    JobStage,
    JobStatus,
    LeaseLostError,
    PermanentJobError,
    RetryableJobError,
)

logger = logging.getLogger("licentra.jobs.worker")

DEFAULT_IDLE_SLEEP_SECONDS = 30.0
DEFAULT_ERROR_SLEEP_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class JobContext:
    """Execution handle passed to job handlers without leaking raw secrets."""

    engine: Engine
    job: ClaimedJob
    lease_lost: threading.Event

    def advance_stage(self, stage: JobStage) -> None:
        if self.lease_lost.is_set():
            raise LeaseLostError("Job lease was lost.")
        queue.advance_job_stage(
            self.engine,
            org_id=self.job.org_id,
            job_id=self.job.id,
            lease_token=self.job.lease_token,
            stage=stage,
        )


JobHandler = Callable[[JobContext], None]
TerminalFailureHandler = Callable[[JobContext, str], None]


class EmbeddedJobWorker:
    """Runs one leased job at a time on a single background thread."""

    def __init__(
        self,
        engine: Engine,
        handlers: Mapping[str, JobHandler],
        *,
        worker_mode: WorkerMode,
        on_terminal_failure: Mapping[str, TerminalFailureHandler] | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
        idle_sleep_seconds: float = DEFAULT_IDLE_SLEEP_SECONDS,
        error_sleep_seconds: float = DEFAULT_ERROR_SLEEP_SECONDS,
        rng: random.Random | None = None,
    ) -> None:
        if heartbeat_seconds <= 0 or heartbeat_seconds >= lease_seconds:
            raise ValueError("heartbeat_seconds must be positive and less than lease_seconds.")
        if idle_sleep_seconds <= 0 or error_sleep_seconds <= 0:
            raise ValueError("Sleep intervals must be positive.")

        self._engine = engine
        self._handlers = dict(handlers)
        self._on_terminal_failure = (
            dict(on_terminal_failure) if on_terminal_failure is not None else {}
        )
        self._worker_mode = worker_mode
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._idle_sleep_seconds = idle_sleep_seconds
        self._error_sleep_seconds = error_sleep_seconds
        self._rng = rng

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Start the embedded worker thread only when ``worker_mode == 'embedded'``."""
        if self._worker_mode != "embedded":
            logger.info("worker_not_started worker_mode=%s", self._worker_mode)
            return False
        if self.is_running:
            return True
        self._stop_event.clear()
        self._wake_event.set()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="licentra-job-worker",
            daemon=True,
        )
        self._thread.start()
        logger.info("worker_started worker_mode=%s", self._worker_mode)
        return True

    def wake(self) -> None:
        """Wake the idle worker immediately (for example after enqueueing a job)."""
        self._wake_event.set()

    def stop(self, *, timeout: float = 10.0) -> None:
        """Signal shutdown and wait for the worker thread to exit."""
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
            if not thread.is_alive():
                self._thread = None
        logger.info("worker_stopped")

    def run_once(self) -> bool:
        """Claim and process at most one due job. Returns ``True`` if a job was claimed."""
        job = queue.claim_next_job(self._engine, lease_seconds=self._lease_seconds)
        if job is None:
            return False
        self._execute_job(job)
        return True

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.clear()
            try:
                worked = self.run_once()
            except Exception as exc:
                logger.error(
                    "worker_claim_error error_type=%s",
                    type(exc).__name__,
                )
                self._wait(self._error_sleep_seconds)
                continue

            if not worked:
                self._wait(self._idle_sleep_seconds)

    def _wait(self, seconds: float) -> None:
        self._wake_event.wait(timeout=seconds)

    def _run_heartbeat(
        self,
        job: ClaimedJob,
        stop_hb: threading.Event,
        lease_lost: threading.Event,
    ) -> None:
        while not stop_hb.wait(timeout=self._heartbeat_seconds):
            try:
                renewed = queue.heartbeat_job(
                    self._engine,
                    org_id=job.org_id,
                    job_id=job.id,
                    lease_token=job.lease_token,
                    lease_seconds=self._lease_seconds,
                )
            except Exception as exc:
                logger.warning(
                    "job_heartbeat_error job_id=%s error_type=%s",
                    job.id,
                    type(exc).__name__,
                )
                continue
            if not renewed:
                lease_lost.set()
                logger.warning("job_lease_lost job_id=%s", job.id)
                return

    def _execute_job(self, job: ClaimedJob) -> None:
        # Never log job.payload, document text, secrets, or personal data.
        logger.info(
            "job_claimed job_id=%s job_type=%s attempt=%d max_attempts=%d",
            job.id,
            job.type,
            job.attempts,
            job.max_attempts,
        )
        handler = self._handlers.get(job.type)
        if handler is None:
            self._safe_fail_or_retry(job, error_code="unknown_job_type", permanent=True)
            return

        stop_hb = threading.Event()
        lease_lost = threading.Event()
        hb_thread = threading.Thread(
            target=self._run_heartbeat,
            args=(job, stop_hb, lease_lost),
            name=f"licentra-job-hb-{job.id}",
            daemon=True,
        )
        hb_thread.start()
        outcome: tuple[str, str, bool] | None = None
        try:
            ctx = JobContext(engine=self._engine, job=job, lease_lost=lease_lost)
            handler(ctx)
        except LeaseLostError:
            outcome = ("lease_lost", "", False)
        except JobNotFoundError as exc:
            outcome = ("fail", exc.error_code, True)
        except PermanentJobError as exc:
            outcome = ("fail", exc.error_code, True)
        except RetryableJobError as exc:
            outcome = ("fail", exc.error_code, False)
        except Exception as exc:
            logger.error(
                "job_handler_failed job_id=%s job_type=%s error_type=%s",
                job.id,
                job.type,
                type(exc).__name__,
            )
            outcome = ("fail", "handler_error", False)
        finally:
            stop_hb.set()
            hb_thread.join(timeout=5.0)

        if outcome is None:
            if lease_lost.is_set():
                logger.warning("job_lease_fenced job_id=%s job_type=%s", job.id, job.type)
                return
            try:
                queue.complete_job(
                    self._engine,
                    org_id=job.org_id,
                    job_id=job.id,
                    lease_token=job.lease_token,
                )
                logger.info("job_succeeded job_id=%s job_type=%s", job.id, job.type)
            except LeaseLostError:
                logger.warning("job_lease_fenced job_id=%s job_type=%s", job.id, job.type)
            return

        kind, error_code, permanent = outcome
        if kind == "lease_lost":
            logger.warning("job_lease_fenced job_id=%s job_type=%s", job.id, job.type)
            return
        self._safe_fail_or_retry(job, error_code=error_code, permanent=permanent)

    def _safe_fail_or_retry(
        self,
        job: ClaimedJob,
        *,
        error_code: str,
        permanent: bool,
    ) -> None:
        try:
            new_status = queue.fail_or_retry_job(
                self._engine,
                org_id=job.org_id,
                job_id=job.id,
                lease_token=job.lease_token,
                attempts=job.attempts,
                max_attempts=job.max_attempts,
                error_code=error_code,
                permanent=permanent,
                rng=self._rng,
            )
            logger.info(
                "job_transitioned job_id=%s job_type=%s status=%s error_code=%s",
                job.id,
                job.type,
                new_status.value,
                error_code,
            )
            if new_status == JobStatus.FAILED:
                self._invoke_terminal_failure(job, error_code=error_code)
        except LeaseLostError:
            logger.warning(
                "job_lease_fenced_on_failure job_id=%s job_type=%s",
                job.id,
                job.type,
            )

    def _invoke_terminal_failure(self, job: ClaimedJob, *, error_code: str) -> None:
        callback = self._on_terminal_failure.get(job.type)
        if callback is None:
            return
        try:
            callback(
                JobContext(engine=self._engine, job=job, lease_lost=threading.Event()),
                error_code,
            )
        except Exception as exc:
            logger.error(
                "job_terminal_failure_hook_error job_id=%s job_type=%s error_type=%s",
                job.id,
                job.type,
                type(exc).__name__,
            )
