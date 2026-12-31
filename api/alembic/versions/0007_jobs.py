"""Create jobs tenant table with checks, indexes, forced RLS, and dispatch policies.

Revision ID: 0007_jobs
Revises: 0006_documents
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_jobs"
down_revision: str | Sequence[str] | None = "0006_documents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APP_ORG_EXPR = "NULLIF(current_setting('app.org_id', true), '')::uuid"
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

_TABLE_NAME = "jobs"
_APP_PRIVILEGES = "SELECT, INSERT, UPDATE"
_DISPATCH_UPDATE_COLUMNS = (
    "status, attempts, lease_token, locked_until, last_error_code, started_at, finished_at"
)


def _enable_rls_and_grant() -> None:
    op.execute(f"ALTER TABLE public.{_TABLE_NAME} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{_TABLE_NAME} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant ON public.{_TABLE_NAME} "
        "FOR ALL "
        f"USING (org_id = {_APP_ORG_EXPR}) "
        f"WITH CHECK (org_id = {_APP_ORG_EXPR})"
    )
    op.execute(
        f"CREATE POLICY dispatch_select ON public.{_TABLE_NAME} "
        "FOR SELECT TO licentra_dispatch "
        "USING ("
        "status IN ('queued', 'running') "
        "OR ("
        "status = 'failed' "
        "AND attempts >= max_attempts "
        "AND last_error_code IN ('lease_expired_max_attempts', 'max_attempts_exceeded')"
        ")"
        ")"
    )
    op.execute(
        f"CREATE POLICY dispatch_update ON public.{_TABLE_NAME} "
        "FOR UPDATE TO licentra_dispatch "
        "USING (status IN ('queued', 'running')) "
        "WITH CHECK (status IN ('running', 'failed'))"
    )
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM licentra_app")
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM licentra_dispatch")
    op.execute(f"GRANT {_APP_PRIVILEGES} ON TABLE public.{_TABLE_NAME} TO licentra_app")
    op.execute(f"GRANT SELECT ON TABLE public.{_TABLE_NAME} TO licentra_dispatch")
    op.execute(
        f"GRANT UPDATE ({_DISPATCH_UPDATE_COLUMNS}) ON TABLE public.{_TABLE_NAME} "
        "TO licentra_dispatch"
    )


def _revoke_and_drop_policies() -> None:
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM licentra_app")
    op.execute(
        f"REVOKE UPDATE ({_DISPATCH_UPDATE_COLUMNS}) ON TABLE public.{_TABLE_NAME} "
        "FROM licentra_dispatch"
    )
    op.execute(f"REVOKE ALL ON TABLE public.{_TABLE_NAME} FROM licentra_dispatch")
    op.execute(f"DROP POLICY IF EXISTS dispatch_update ON public.{_TABLE_NAME}")
    op.execute(f"DROP POLICY IF EXISTS dispatch_select ON public.{_TABLE_NAME}")
    op.execute(f"DROP POLICY IF EXISTS tenant ON public.{_TABLE_NAME}")


def upgrade() -> None:
    op.create_table(
        _TABLE_NAME,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "organizations.id",
                name="fk_jobs_org_id_organizations",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'queued'"),
        ),
        sa.Column("stage", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("4")),
        sa.Column(
            "run_after",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("lease_token", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dedupe_key", sa.Text(), nullable=True),
        sa.Column("last_error_code", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                name="fk_jobs_created_by_users",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.UniqueConstraint("org_id", "id", name="uq_jobs_org_id"),
        sa.CheckConstraint(_JOB_TYPE_CHECK_SQL, name="ck_jobs_type_non_blank"),
        sa.CheckConstraint(_JOB_PAYLOAD_CHECK_SQL, name="ck_jobs_payload_object"),
        sa.CheckConstraint(_JOB_STATUS_CHECK_SQL, name="ck_jobs_status"),
        sa.CheckConstraint(_JOB_STAGE_CHECK_SQL, name="ck_jobs_stage"),
        sa.CheckConstraint(_JOB_ATTEMPTS_CHECK_SQL, name="ck_jobs_attempts_non_negative"),
        sa.CheckConstraint(_JOB_MAX_ATTEMPTS_CHECK_SQL, name="ck_jobs_max_attempts_positive"),
        sa.CheckConstraint(_JOB_ATTEMPTS_WITHIN_MAX_CHECK_SQL, name="ck_jobs_attempts_within_max"),
        sa.CheckConstraint(_JOB_DEDUPE_KEY_CHECK_SQL, name="ck_jobs_dedupe_key_non_blank"),
        sa.CheckConstraint(_JOB_ERROR_CODE_CHECK_SQL, name="ck_jobs_last_error_code_non_blank"),
        sa.CheckConstraint(_JOB_RUNNING_LEASE_CHECK_SQL, name="ck_jobs_running_lease"),
    )
    op.create_index("ix_jobs_status_run_after", _TABLE_NAME, ["status", "run_after"])
    op.create_index(
        "uq_jobs_org_dedupe_active",
        _TABLE_NAME,
        ["org_id", "dedupe_key"],
        unique=True,
        postgresql_where=sa.text("dedupe_key IS NOT NULL AND status IN ('queued', 'running')"),
    )
    op.create_index(
        "ix_jobs_running_locked_until",
        _TABLE_NAME,
        ["locked_until"],
        postgresql_where=sa.text("status = 'running'"),
    )
    _enable_rls_and_grant()


def downgrade() -> None:
    _revoke_and_drop_policies()
    op.execute(f"ALTER TABLE public.{_TABLE_NAME} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{_TABLE_NAME} DISABLE ROW LEVEL SECURITY")
    op.drop_index("ix_jobs_running_locked_until", table_name=_TABLE_NAME)
    op.drop_index("uq_jobs_org_dedupe_active", table_name=_TABLE_NAME)
    op.drop_index("ix_jobs_status_run_after", table_name=_TABLE_NAME)
    op.drop_table(_TABLE_NAME)
