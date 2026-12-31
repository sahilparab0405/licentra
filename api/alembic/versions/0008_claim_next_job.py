"""Create SECURITY DEFINER claim_next_job function owned by licentra_dispatch.

Revision ID: 0008_claim_next_job
Revises: 0007_jobs
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_claim_next_job"
down_revision: str | Sequence[str] | None = "0007_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CLAIM_NEXT_JOB_SQL = """
CREATE FUNCTION public.claim_next_job(p_lease_seconds integer DEFAULT 120)
RETURNS TABLE(
    id uuid,
    org_id uuid,
    type text,
    payload jsonb,
    stage text,
    attempts integer,
    max_attempts integer,
    lease_token uuid,
    locked_until timestamptz
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_now timestamptz := pg_catalog.now();
    v_job_id uuid;
    v_org_id uuid;
    v_type text;
    v_payload jsonb;
    v_status text;
    v_stage text;
    v_attempts integer;
    v_max_attempts integer;
    v_lease_token uuid;
    v_locked_until timestamptz;
BEGIN
    IF p_lease_seconds IS NULL OR p_lease_seconds < 1 OR p_lease_seconds > 3600 THEN
        RAISE EXCEPTION 'p_lease_seconds must be between 1 and 3600'
            USING ERRCODE = '22023';
    END IF;

    LOOP
        SELECT j.id, j.org_id, j.type, j.payload, j.status, j.stage, j.attempts, j.max_attempts
        INTO v_job_id, v_org_id, v_type, v_payload, v_status, v_stage, v_attempts, v_max_attempts
        FROM public.jobs AS j
        WHERE (j.status = 'queued' AND j.run_after <= v_now)
           OR (j.status = 'running' AND j.locked_until < v_now)
        ORDER BY j.run_after, j.created_at, j.id
        FOR UPDATE OF j SKIP LOCKED
        LIMIT 1;

        IF NOT FOUND THEN
            RETURN;
        END IF;

        IF v_attempts >= v_max_attempts THEN
            -- No RETURNING: dispatch_select only exposes queued, running, and D6 terminal failures.
            UPDATE public.jobs AS j
            SET status = 'failed',
                lease_token = NULL,
                locked_until = NULL,
                last_error_code = CASE
                    WHEN v_status = 'running' THEN 'lease_expired_max_attempts'
                    ELSE 'max_attempts_exceeded'
                END,
                finished_at = v_now
            WHERE j.id = v_job_id;
            CONTINUE;
        END IF;

        v_lease_token := pg_catalog.gen_random_uuid();
        v_locked_until := v_now + pg_catalog.make_interval(secs => p_lease_seconds);

        UPDATE public.jobs AS j
        SET status = 'running',
            attempts = v_attempts + 1,
            lease_token = v_lease_token,
            locked_until = v_locked_until,
            started_at = COALESCE(j.started_at, v_now)
        WHERE j.id = v_job_id;

        id := v_job_id;
        org_id := v_org_id;
        type := v_type;
        payload := v_payload;
        stage := v_stage;
        attempts := v_attempts + 1;
        max_attempts := v_max_attempts;
        lease_token := v_lease_token;
        locked_until := v_locked_until;
        RETURN NEXT;
        RETURN;
    END LOOP;
END;
$$
""".strip()


def _require_dispatch_set_role() -> None:
    bind = op.get_bind()
    row = bind.execute(
        sa.text(
            "SELECT current_user AS current_role, "
            "to_regrole('licentra_dispatch') IS NOT NULL AS role_exists"
        )
    ).one()
    current_role = str(row[0])
    role_exists = bool(row[1])
    if current_role != "licentra_owner":
        raise RuntimeError(
            f"Revision 0008_claim_next_job must run as 'licentra_owner' (got {current_role!r})."
        )
    if not role_exists:
        raise RuntimeError(
            "Role 'licentra_dispatch' must exist before running revision 0008_claim_next_job."
        )
    can_set = bool(
        bind.execute(
            sa.text("SELECT pg_has_role(current_user, 'licentra_dispatch', 'SET')")
        ).scalar_one()
    )
    if not can_set:
        raise RuntimeError(
            "Migration role 'licentra_owner' requires temporary SET membership in "
            "'licentra_dispatch' for revision 0008_claim_next_job. "
            "Grant it as an admin before running Alembic and revoke it immediately afterward: "
            "GRANT licentra_dispatch TO licentra_owner WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;"
        )


def upgrade() -> None:
    _require_dispatch_set_role()

    # Create function directly as licentra_dispatch so proowner and proacl grantor match.
    op.execute("GRANT CREATE ON SCHEMA public TO licentra_dispatch")
    op.execute("SET LOCAL ROLE licentra_dispatch")
    op.execute(_CLAIM_NEXT_JOB_SQL)
    op.execute("REVOKE ALL ON FUNCTION public.claim_next_job(integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_next_job(integer) TO licentra_app")
    op.execute("RESET ROLE")
    op.execute("REVOKE CREATE ON SCHEMA public FROM licentra_dispatch")


def downgrade() -> None:
    _require_dispatch_set_role()

    op.execute("SET LOCAL ROLE licentra_dispatch")
    op.execute("REVOKE EXECUTE ON FUNCTION public.claim_next_job(integer) FROM licentra_app")
    op.execute("DROP FUNCTION IF EXISTS public.claim_next_job(integer)")
    op.execute("RESET ROLE")
