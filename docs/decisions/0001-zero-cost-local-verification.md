# ADR 0001: Permanent ₹0 Local Verification Without Hosted GitHub Actions

- **Status:** Accepted (2026-12-25)
- **Scope:** T03-E, Milestone M0 (`M0-2` deviation)
- **Spec:** [docs/blueprint.md](../blueprint.md) (left unchanged)

## Context

GitHub Free tracks private-repository GitHub-hosted Actions usage as a depletable monthly monetary compute allowance ($12/month, equivalent to ~2,000 standard 2-core Linux minutes/month, plus 500 MB of artifact/cache storage).

Licentra operates under a strict permanent **₹0** requirement:

- No paid subscriptions, upgrades, or free trials.
- No credit cards or payment methods attached.
- No paid fallback or overage billing.
- No dependency on depletable monetary compute allowances.

## Decision

1. **Keep the GitHub repository private and disable hosted Actions.**
   - Disable GitHub Actions at the repository level in GitHub settings so no hosted workflow can execute automatically or accidentally.
   - Change `.github/workflows/ci.yml` triggers from `push`/`pull_request` to `workflow_dispatch:` only, retaining it as a manual reference recipe (including `typecheck:functions` and `typecheck:tests` in the `web` job and the verified `pgvector/pgvector:pg17` setup in the `api` job).
   - Do not run hosted GitHub Actions workflows.

2. **Make local verification the authoritative gate (M0-2 deviation).**
   - Blueprint v2.0 Section 23 (`M0-2`) expects CI to run lint, types, tests, and build, and Section 21 expects CI to run migrations with the owner URL before deploying.
   - Under this approved deviation, `docs/blueprint.md` remains untouched while authoritative checks run locally on Windows (`uv`/`ruff`/`mypy`/`pytest` and Node 24 `npm ci`/`lint`/`typecheck`/`typecheck:functions`/`typecheck:tests`/`test`/`build`).
   - Database migrations (`alembic upgrade head`) are executed manually from the local machine with `MIGRATION_DATABASE_URL` scoped strictly to that single command and unset immediately afterward.

3. **Keep deployments independent of GitHub Actions.**
   - **Render Free** builds `api/Dockerfile` and deploys directly via its native GitHub integration (configure Auto-Deploy to *On Commit* or *Manual*, never *After CI Checks Pass*).
   - **Cloudflare Pages Free** builds `web/dist` and deploys `web/functions/api/[[path]].ts` directly via its native GitHub integration.
   - Neither service relies on GitHub Actions.

4. **Preserve all database roles and T02 safety invariants.**
   - Retain `licentra_owner`, `licentra_app`, `licentra_dispatch`, and `licentra_purge`.
   - Never grant `licentra_app` superuser, `BYPASSRLS`, `CREATEDB`, `CREATEROLE`, privileged-role membership, or table ownership.
   - Never place `MIGRATION_DATABASE_URL` in Render, Cloudflare, or any running API environment.
   - Preserve future `ENABLE + FORCE RLS`, transaction-local tenant context, and pool-reuse isolation testing against real PostgreSQL 17.

## Pre-deployment stop gates

Before deploying or connecting external services:

- **Render payment & spend gate:** Explicitly verify that no payment method is attached and that spend/billing settings cannot convert excess usage into billable charges. Stop if billing protection cannot be confirmed.
- **Neon Free & role-compatibility gate:** Create a separate Licentra Neon Free project (never CrewSync's database), verify free-tier limits, and probe `scripts/bootstrap_roles.sql` (`ALTER SCHEMA public OWNER TO licentra_owner`, SQL-created `licentra_app` attributes and memberships) before connecting Render. Never upgrade plans or weaken T02 role-safety checks to recover access.

## Consequences & trade-offs

- Hosted GitHub Actions compute usage drops to zero permanently.
- Pre-push quality relies on running the documented local commands consistently before every approved commit/push.
- Render Free's build confirms `api/Dockerfile` builds and boots on Linux, but does not run automated post-build filesystem assertions (such as verifying `tests/` and `alembic/` are absent from `/app`).
- Free-tier quotas for Render, Cloudflare Pages, and Neon remain external provider terms that must be rechecked before public launch.
- Neon Free does not support `file_fdw` and does not provide the traditional `postgres` superuser; authoritative PostgreSQL 17 security testing belongs on local PostgreSQL 17, not Neon.

## Deferred items

- **Native PostgreSQL 17 on Windows (Manual startup):** Deferred for now; required before re-running the 15 `@pytest.mark.postgres` tests locally (previously passed once on commit `eb7f50f`) and for T04+ RLS testing.
- **`scripts/verify_local.ps1`:** Deferred until native PostgreSQL 17 installation and local verification commands are confirmed end-to-end.
- **Daily maintenance cron (`maintenance.yml`, T25):** Left unresolved until T25; Blueprint Section 16 already specifies that expiry is also computed on read.
