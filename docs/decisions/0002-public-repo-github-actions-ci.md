# ADR 0002: Public Repository GitHub Actions CI

- **Status:** Accepted (2026-12-26)
- **Scope:** T03-E, Milestone M0 (`M0-2`)
- **Supersedes (partial):** [ADR 0001](0001-zero-cost-local-verification.md) — supersedes **only** the decision to disable GitHub Actions for a private repository. All other decisions in ADR 0001 remain in force.
- **Spec:** [docs/blueprint.md](../blueprint.md) (left unchanged)

## Context

In [ADR 0001](0001-zero-cost-local-verification.md), GitHub Actions was initially disabled because Licentra was a **private** repository. On GitHub Free, private-repository Actions compute is tracked against a depletable monthly monetary allowance ($12/month, equivalent to ~2,000 standard 2-core Linux minutes/month, plus 500 MB of artifact/cache storage), and Licentra operates under a strict **₹0** constraint with no payment method or paid fallback.

After completing a full read-only public-repository safety audit (zero secrets, credentials, `.env` files, or private data across the working tree and commit history), Licentra was changed to a **public** GitHub portfolio repository and GitHub Actions was re-enabled.

Standard GitHub-hosted `ubuntu-latest` runners for public repositories are free under GitHub's current policy.

## Decision

1. **Re-enable GitHub Actions on standard `ubuntu-latest` runners only.**
   - Every job in `.github/workflows/ci.yml` must use `runs-on: ubuntu-latest`.
   - No larger runners, paid services, subscriptions, payment methods, or paid fallbacks are permitted.
   - If GitHub changes its policy or introduces billing exposure, stop and reassess rather than incur charges (falling back to local verification).

2. **Keep triggers manual and permissions least-privilege.**
   - `.github/workflows/ci.yml` currently uses `workflow_dispatch:` **only**. Automatic `push` and `pull_request` triggers are **not** enabled by this decision.
   - Top-level workflow permissions remain `permissions: contents: read`.

3. **Scope of CI verification.**
   - **API job (`ubuntu-latest`):** runs `uv sync --frozen`, Ruff lint and format checks, `mypy app tests alembic`, PostgreSQL 17 integration tests against an ephemeral `pgvector/pgvector:pg17` service (with `MIGRATION_DATABASE_URL` scoped strictly to the Alembic step and verified absent during `pytest`), and `docker build -t licentra-api:ci ./api` with secret-free smoke checks (non-root user, single-worker `${PORT:-10000}` startup command without `--proxy-headers`/`--reload`, no sensitive keys in `Config.Env`, `/app/tests`, `/app/alembic`, `/app/alembic.ini`, and any nested `.env*` absent, and `app.main` import without a database or secrets).
   - **Web job (`ubuntu-latest`):** runs `npm ci`, ESLint, `typecheck`, `typecheck:functions`, `typecheck:tests`, Vitest tests, and the Vite production build on Node 24.

4. **Strict secret and external-service isolation.**
   - CI must **not** use production credentials, GitHub Actions secrets, Neon, Render, Cloudflare, or live AI providers.
   - Ephemeral localhost-only test passwords exist solely for the disposable CI PostgreSQL container.

5. **Partial supersession of ADR 0001.**
   - [ADR 0001](0001-zero-cost-local-verification.md) remains **unchanged** as the historical record.
   - ADR 0002 supersedes **only** ADR 0001's GitHub Actions disablement decision. Independent native Git deployments for Render Free and Cloudflare Pages Free, manual local migrations with `MIGRATION_DATABASE_URL` isolated from runtime, all T02 database-role and RLS invariants, pre-deployment stop gates (Render no-payment/spend check and Neon Free role-compatibility probe), and deferred items (`scripts/verify_local.ps1`, T25 `maintenance.yml`, local PostgreSQL 17 server) remain in effect.

## Consequences

- Real Linux PostgreSQL 17 security tests (`SUPERUSER`, `BYPASSRLS`, `file_fdw`) and production Docker build/smoke checks can run on `ubuntu-latest` at ₹0 without installing Docker or PostgreSQL Server on the local Windows laptop.
- CI is **not** considered green until a real GitHub Actions run has been observed to succeed.
- Re-enabling automatic `push`/`pull_request` triggers later requires a separate explicit decision and review (keeping `pull_request`, never `pull_request_target`, and zero secrets).
- Local verification before approved commits/pushes remains good practice and serves as the fallback if GitHub terms ever change.
