"""Lease-fenced PostgreSQL job queue operations."""

import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.errors import UniqueViolation
from sqlalchemy import Connection, Engine, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from app.core.tenancy import tenant_begin
from app.jobs.models import Job
from app.jobs.schemas import (
    DEFAULT_BACKOFF_BASE_SECONDS,
    DEFAULT_BACKOFF_MAX_SECONDS,
    DEFAULT_LEASE_SECONDS,
    DEFAULT_MAX_ATTEMPTS,
    ClaimedJob,
    EnqueueResult,
    JobResponse,
    JobStage,
    JobStatus,
    LeaseLostError,
)

_CLAIM_NEXT_JOB_SQL = text(
    "SELECT id, org_id, type, payload, stage, attempts, max_attempts, lease_token, locked_until "
    "FROM public.claim_next_job(:lease_seconds)"
)
_ACTIVE_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)
_DEDUPE_INDEX_NAME = "uq_jobs_org_dedupe_active"


def _is_dedupe_unique_violation(exc: IntegrityError) -> bool:
    orig = exc.orig
    if not isinstance(orig, UniqueViolation):
        return False
    if getattr(orig, "sqlstate", None) != "23505":
        return False
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None) == _DEDUPE_INDEX_NAME


def _normalize_error_code(error_code: str) -> str:
    cleaned = error_code.strip()
    if not cleaned:
        raise ValueError("error_code must be non-blank.")
    return cleaned


def compute_retry_delay_seconds(
    attempts: int,
    *,
    base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
    max_seconds: float = DEFAULT_BACKOFF_MAX_SECONDS,
    rng: random.Random | None = None,
) -> float:
    """Return bounded exponential backoff with equal jitter in seconds."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1.")
    if base_seconds <= 0 or max_seconds < base_seconds:
        raise ValueError("Invalid backoff bounds.")
    cap = min(max_seconds, base_seconds * (2 ** (attempts - 1)))
    generator = rng if rng is not None else random.Random()
    jitter = generator.uniform(0.0, cap * 0.5)
    return min(max_seconds, cap * 0.5 + jitter)


def enqueue_job(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    job_type: str,
    payload: dict[str, Any] | None = None,
    created_by: uuid.UUID | None = None,
    dedupe_key: str | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    run_after: datetime | None = None,
) -> EnqueueResult:
    """Insert a queued job inside the caller's tenant-scoped transaction.

    Uses a SAVEPOINT when ``dedupe_key`` is supplied so a conflict against
    ``uq_jobs_org_dedupe_active`` returns the existing active job ID without
    aborting the enclosing transaction.
    """
    cleaned_type = job_type.strip()
    if not cleaned_type:
        raise ValueError("job_type must be non-blank.")
    cleaned_dedupe = None
    if dedupe_key is not None:
        cleaned_dedupe = dedupe_key.strip()
        if not cleaned_dedupe:
            raise ValueError("dedupe_key must not be blank.")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")

    job_payload = dict(payload) if payload is not None else {}
    job_id = uuid.uuid4()
    values: dict[str, Any] = {
        "id": job_id,
        "org_id": org_id,
        "type": cleaned_type,
        "payload": job_payload,
        "status": JobStatus.QUEUED.value,
        "stage": None,
        "attempts": 0,
        "max_attempts": max_attempts,
        "dedupe_key": cleaned_dedupe,
        "created_by": created_by,
    }
    if run_after is not None:
        values["run_after"] = run_after

    if cleaned_dedupe is None:
        conn.execute(insert(Job).values(**values))
        return EnqueueResult(job_id=job_id, created=True)

    try:
        with conn.begin_nested():
            conn.execute(insert(Job).values(**values))
    except IntegrityError as exc:
        if not _is_dedupe_unique_violation(exc):
            raise
        existing_id = conn.execute(
            select(Job.id).where(
                Job.org_id == org_id,
                Job.dedupe_key == cleaned_dedupe,
                Job.status.in_(_ACTIVE_STATUSES),
            )
        ).scalar_one_or_none()
        if existing_id is None:
            raise
        return EnqueueResult(job_id=existing_id, created=False)

    return EnqueueResult(job_id=job_id, created=True)


def claim_next_job(
    engine: Engine,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> ClaimedJob | None:
    """Atomically claim one due or lease-expired job via ``licentra_dispatch``."""
    if lease_seconds < 1 or lease_seconds > 3600:
        raise ValueError("lease_seconds must be between 1 and 3600.")

    with engine.begin() as conn:
        row = conn.execute(
            _CLAIM_NEXT_JOB_SQL,
            {"lease_seconds": lease_seconds},
        ).one_or_none()

    if row is None:
        return None

    job_id, org_id, job_type, payload, stage, attempts, max_attempts, lease_token, locked_until = (
        row
    )
    return ClaimedJob(
        id=job_id,
        org_id=org_id,
        type=str(job_type),
        payload=dict(payload),
        stage=str(stage) if stage is not None else None,
        attempts=int(attempts),
        max_attempts=int(max_attempts),
        lease_token=lease_token,
        locked_until=locked_until,
    )


def heartbeat_job(
    engine: Engine,
    *,
    org_id: uuid.UUID,
    job_id: uuid.UUID,
    lease_token: uuid.UUID,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: datetime | None = None,
) -> bool:
    """Extend an active job's lease only if the caller still owns ``lease_token``."""
    if lease_seconds < 1 or lease_seconds > 3600:
        raise ValueError("lease_seconds must be between 1 and 3600.")
    current_time = now if now is not None else datetime.now(UTC)
    new_locked_until = current_time + timedelta(seconds=lease_seconds)

    with tenant_begin(engine, org_id=org_id) as conn:
        result = conn.execute(
            update(Job)
            .where(
                Job.id == job_id,
                Job.org_id == org_id,
                Job.status == JobStatus.RUNNING.value,
                Job.lease_token == lease_token,
                Job.locked_until >= current_time,
            )
            .values(
                heartbeat_at=current_time,
                locked_until=new_locked_until,
            )
        )
    return result.rowcount == 1


def advance_job_stage(
    engine: Engine,
    *,
    org_id: uuid.UUID,
    job_id: uuid.UUID,
    lease_token: uuid.UUID,
    stage: JobStage,
) -> None:
    """Record the current pipeline stage only if the caller still holds ``lease_token``."""
    with tenant_begin(engine, org_id=org_id) as conn:
        assert_job_lease_held(
            conn,
            org_id=org_id,
            job_id=job_id,
            lease_token=lease_token,
            stage=stage,
        )


def assert_job_lease_held(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    job_id: uuid.UUID,
    lease_token: uuid.UUID,
    stage: JobStage | None = None,
) -> None:
    """Lock and verify ``lease_token`` inside the caller's open tenant transaction.

    Raises :class:`LeaseLostError` when the job is no longer running under
    ``lease_token``, rolling back any dependent writes in the same transaction.
    """
    if stage is not None:
        result = conn.execute(
            update(Job)
            .where(
                Job.id == job_id,
                Job.org_id == org_id,
                Job.status == JobStatus.RUNNING.value,
                Job.lease_token == lease_token,
            )
            .values(stage=stage.value)
        )
        if result.rowcount != 1:
            raise LeaseLostError("Job lease is no longer held; stage update refused.")
        return

    row = conn.execute(
        select(Job.id)
        .where(
            Job.id == job_id,
            Job.org_id == org_id,
            Job.status == JobStatus.RUNNING.value,
            Job.lease_token == lease_token,
        )
        .with_for_update()
    ).one_or_none()
    if row is None:
        raise LeaseLostError("Job lease is no longer held; write refused.")


def complete_job(
    engine: Engine,
    *,
    org_id: uuid.UUID,
    job_id: uuid.UUID,
    lease_token: uuid.UUID,
    now: datetime | None = None,
) -> None:
    """Mark a leased job succeeded and clear its lease."""
    current_time = now if now is not None else datetime.now(UTC)
    with tenant_begin(engine, org_id=org_id) as conn:
        result = conn.execute(
            update(Job)
            .where(
                Job.id == job_id,
                Job.org_id == org_id,
                Job.status == JobStatus.RUNNING.value,
                Job.lease_token == lease_token,
            )
            .values(
                status=JobStatus.SUCCEEDED.value,
                lease_token=None,
                locked_until=None,
                last_error_code=None,
                finished_at=current_time,
            )
        )
    if result.rowcount != 1:
        raise LeaseLostError("Job lease is no longer held; completion refused.")


def fail_or_retry_job(
    engine: Engine,
    *,
    org_id: uuid.UUID,
    job_id: uuid.UUID,
    lease_token: uuid.UUID,
    attempts: int,
    max_attempts: int,
    error_code: str,
    permanent: bool = False,
    now: datetime | None = None,
    rng: random.Random | None = None,
) -> JobStatus:
    """Re-queue with bounded backoff+jitter or terminally fail a leased job."""
    cleaned_code = _normalize_error_code(error_code)
    current_time = now if now is not None else datetime.now(UTC)
    should_fail = permanent or attempts >= max_attempts

    if should_fail:
        target_status = JobStatus.FAILED
        values: dict[str, Any] = {
            "status": JobStatus.FAILED.value,
            "lease_token": None,
            "locked_until": None,
            "last_error_code": cleaned_code,
            "finished_at": current_time,
        }
    else:
        delay = compute_retry_delay_seconds(attempts, rng=rng)
        target_status = JobStatus.QUEUED
        values = {
            "status": JobStatus.QUEUED.value,
            "lease_token": None,
            "locked_until": None,
            "last_error_code": cleaned_code,
            "run_after": current_time + timedelta(seconds=delay),
        }

    with tenant_begin(engine, org_id=org_id) as conn:
        result = conn.execute(
            update(Job)
            .where(
                Job.id == job_id,
                Job.org_id == org_id,
                Job.status == JobStatus.RUNNING.value,
                Job.lease_token == lease_token,
            )
            .values(**values)
        )
    if result.rowcount != 1:
        raise LeaseLostError("Job lease is no longer held; failure/retry update refused.")
    return target_status


def get_job_by_id(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    job_id: uuid.UUID,
) -> JobResponse | None:
    """Return publicly observable job state scoped to ``org_id`` or ``None``."""
    row = conn.execute(
        select(
            Job.id,
            Job.org_id,
            Job.type,
            Job.status,
            Job.stage,
            Job.attempts,
            Job.max_attempts,
            Job.run_after,
            Job.last_error_code,
            Job.started_at,
            Job.finished_at,
            Job.created_at,
        ).where(
            Job.org_id == org_id,
            Job.id == job_id,
        )
    ).one_or_none()
    if row is None:
        return None
    (
        rec_id,
        rec_org_id,
        rec_type,
        rec_status,
        rec_stage,
        rec_attempts,
        rec_max_attempts,
        rec_run_after,
        rec_last_error_code,
        rec_started_at,
        rec_finished_at,
        rec_created_at,
    ) = row
    return JobResponse(
        id=rec_id,
        org_id=rec_org_id,
        type=str(rec_type),
        status=JobStatus(rec_status),
        stage=JobStage(rec_stage) if rec_stage is not None else None,
        attempts=int(rec_attempts),
        max_attempts=int(rec_max_attempts),
        run_after=rec_run_after,
        last_error_code=str(rec_last_error_code) if rec_last_error_code is not None else None,
        started_at=rec_started_at,
        finished_at=rec_finished_at,
        created_at=rec_created_at,
    )


def get_latest_job_by_dedupe_key(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    job_type: str,
    dedupe_key: str,
) -> JobResponse | None:
    """Return the newest job for ``(org_id, job_type, dedupe_key)`` or ``None``."""
    cleaned_type = job_type.strip()
    cleaned_dedupe = dedupe_key.strip()
    if not cleaned_type or not cleaned_dedupe:
        raise ValueError("job_type and dedupe_key must be non-blank.")
    row = conn.execute(
        select(
            Job.id,
            Job.org_id,
            Job.type,
            Job.status,
            Job.stage,
            Job.attempts,
            Job.max_attempts,
            Job.run_after,
            Job.last_error_code,
            Job.started_at,
            Job.finished_at,
            Job.created_at,
        )
        .where(
            Job.org_id == org_id,
            Job.type == cleaned_type,
            Job.dedupe_key == cleaned_dedupe,
        )
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        return None
    (
        rec_id,
        rec_org_id,
        rec_type,
        rec_status,
        rec_stage,
        rec_attempts,
        rec_max_attempts,
        rec_run_after,
        rec_last_error_code,
        rec_started_at,
        rec_finished_at,
        rec_created_at,
    ) = row
    return JobResponse(
        id=rec_id,
        org_id=rec_org_id,
        type=str(rec_type),
        status=JobStatus(rec_status),
        stage=JobStage(rec_stage) if rec_stage is not None else None,
        attempts=int(rec_attempts),
        max_attempts=int(rec_max_attempts),
        run_after=rec_run_after,
        last_error_code=str(rec_last_error_code) if rec_last_error_code is not None else None,
        started_at=rec_started_at,
        finished_at=rec_finished_at,
        created_at=rec_created_at,
    )


def is_latest_failed_job(
    conn: Connection,
    *,
    org_id: uuid.UUID,
    job_id: uuid.UUID,
    job_type: str,
    dedupe_key: str,
) -> bool:
    """Return ``True`` iff ``job_id`` is the newest job for the key and has status ``failed``."""
    latest = get_latest_job_by_dedupe_key(
        conn,
        org_id=org_id,
        job_type=job_type,
        dedupe_key=dedupe_key,
    )
    return latest is not None and latest.id == job_id and latest.status == JobStatus.FAILED
