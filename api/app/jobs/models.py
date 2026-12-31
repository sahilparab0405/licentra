import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

_JOB_TYPE_CHECK_SQL = "btrim(type) <> ''"
_JOB_PAYLOAD_CHECK_SQL = "jsonb_typeof(payload) = 'object'"
_JOB_STATUS_CHECK_SQL = "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')"
_JOB_STAGE_CHECK_SQL = (
    "stage IS NULL OR stage IN ('validate', 'text', 'segment', 'extract', 'ground', 'sweep')"
)
_JOB_ATTEMPTS_CHECK_SQL = "attempts >= 0"
_JOB_MAX_ATTEMPTS_CHECK_SQL = "max_attempts >= 1"
_JOB_ATTEMPTS_WITHIN_MAX_CHECK_SQL = "attempts <= max_attempts"
_JOB_DEDUPE_KEY_CHECK_SQL = "dedupe_key IS NULL OR btrim(dedupe_key) <> ''"
_JOB_ERROR_CODE_CHECK_SQL = "last_error_code IS NULL OR btrim(last_error_code) <> ''"
_JOB_RUNNING_LEASE_CHECK_SQL = (
    "status <> 'running' OR (lease_token IS NOT NULL AND locked_until IS NOT NULL)"
)


class Job(Base):
    """Tenant-scoped background job queue record with forced RLS and lease fencing."""

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("org_id", "id", name="uq_jobs_org_id"),
        CheckConstraint(_JOB_TYPE_CHECK_SQL, name="ck_jobs_type_non_blank"),
        CheckConstraint(_JOB_PAYLOAD_CHECK_SQL, name="ck_jobs_payload_object"),
        CheckConstraint(_JOB_STATUS_CHECK_SQL, name="ck_jobs_status"),
        CheckConstraint(_JOB_STAGE_CHECK_SQL, name="ck_jobs_stage"),
        CheckConstraint(_JOB_ATTEMPTS_CHECK_SQL, name="ck_jobs_attempts_non_negative"),
        CheckConstraint(_JOB_MAX_ATTEMPTS_CHECK_SQL, name="ck_jobs_max_attempts_positive"),
        CheckConstraint(_JOB_ATTEMPTS_WITHIN_MAX_CHECK_SQL, name="ck_jobs_attempts_within_max"),
        CheckConstraint(_JOB_DEDUPE_KEY_CHECK_SQL, name="ck_jobs_dedupe_key_non_blank"),
        CheckConstraint(_JOB_ERROR_CODE_CHECK_SQL, name="ck_jobs_last_error_code_non_blank"),
        CheckConstraint(_JOB_RUNNING_LEASE_CHECK_SQL, name="ck_jobs_running_lease"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "organizations.id",
            name="fk_jobs_org_id_organizations",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    type: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="queued",
        server_default=text("'queued'"),
    )
    stage: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=4,
        server_default=text("4"),
    )
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_jobs_created_by_users", ondelete="SET NULL"),
        nullable=True,
    )


Index("ix_jobs_status_run_after", Job.status, Job.run_after)
Index(
    "uq_jobs_org_dedupe_active",
    Job.org_id,
    Job.dedupe_key,
    unique=True,
    postgresql_where=text("dedupe_key IS NOT NULL AND status IN ('queued', 'running')"),
)
Index(
    "ix_jobs_running_locked_until",
    Job.locked_until,
    postgresql_where=text("status = 'running'"),
)
