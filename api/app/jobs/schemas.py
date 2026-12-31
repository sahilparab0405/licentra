import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

DEFAULT_LEASE_SECONDS = 120
DEFAULT_HEARTBEAT_SECONDS = 30.0
DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_BACKOFF_BASE_SECONDS = 5.0
DEFAULT_BACKOFF_MAX_SECONDS = 300.0
LEASE_EXPIRED_MAX_ATTEMPTS_CODE = "lease_expired_max_attempts"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobStage(StrEnum):
    VALIDATE = "validate"
    TEXT = "text"
    SEGMENT = "segment"
    EXTRACT = "extract"
    GROUND = "ground"
    SWEEP = "sweep"


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    id: uuid.UUID
    org_id: uuid.UUID
    type: str
    payload: dict[str, Any]
    stage: str | None
    attempts: int
    max_attempts: int
    lease_token: uuid.UUID
    locked_until: datetime


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    job_id: uuid.UUID
    created: bool


class JobError(Exception):
    """Base error for background job queue and worker operations."""


class LeaseLostError(JobError):
    """Raised when a stage, completion, or failure write loses its lease fence."""


class RetryableJobError(JobError):
    """Raised by a handler for transient failures eligible for bounded retry."""

    def __init__(self, error_code: str = "retryable_error") -> None:
        cleaned = error_code.strip()
        self.error_code = cleaned or "retryable_error"
        super().__init__(self.error_code)


class PermanentJobError(JobError):
    """Raised by a handler for non-retryable failures that terminate immediately."""

    def __init__(self, error_code: str = "permanent_error") -> None:
        cleaned = error_code.strip()
        self.error_code = cleaned or "permanent_error"
        super().__init__(self.error_code)


class JobNotFoundError(PermanentJobError):
    """Raised when a job payload references a missing or cross-tenant record."""

    def __init__(self, error_code: str = "not_found") -> None:
        super().__init__(error_code)


class JobResponse(BaseModel):
    """Publicly observable job state; excludes lease tokens, payloads, and dedupe keys."""

    id: uuid.UUID
    org_id: uuid.UUID
    type: str
    status: JobStatus
    stage: JobStage | None
    attempts: int
    max_attempts: int
    run_after: datetime
    last_error_code: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
