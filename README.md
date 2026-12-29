# Licentra

Creator usage-rights management platform. Spec: [docs/blueprint.md](docs/blueprint.md) (Version 2.0).

> AI reads the contract, a person confirms it, tested rules decide, and every answer shows its evidence.

## Current status

Task **T01** (repository, tooling, `AGENTS.md`, CI) and **T02** (database foundation, role bootstrap, typed config, startup role-safety check, `/api/v1/readyz`, Alembic scaffold) are complete (`eb7f50f`).
**T03-A** through **T03-E** (backend proxy auth, `api/Dockerfile`, Cloudflare Pages `/api/*` proxy, `ServerWakeNotice`, CI hardening + Docker verification, and first green public-repo CI run) are implemented, and **T03 Gate 2** (Neon Free PostgreSQL 17 direct and pooled runtime-role verification plus pooled transaction-local reset) has **passed**. **T04** (Argon2id security foundation, `users`/`sessions`/`rate_limits` migration `0001_identity_and_rate_limits` applied on Neon Free PG17, authentication backend, and minimal sign-in frontend) is **complete** (initially deployed at `1d259ce` on **Render Free** `https://licentra-api.onrender.com` and **Cloudflare Pages Free** `https://licentra-8w3.pages.dev`). Live verification confirmed `GET /api/v1/auth/me` returns HTTP `401` (`unauthenticated`) and `POST /api/v1/auth/register` (with a valid body) returns HTTP `403` (`registration_disabled`). **No seeded demo account exists yet** — live authenticated HTTP workflows remain deferred until **T20**. **T05** (**T05-B** pure 5-role RBAC engine, **T05-C** `organizations`/`memberships`/`invites` migration `0002_orgs_memberships_invites` applied and verified on Neon Free PG17, and **T05-D** organization/membership/invite workflows and APIs at commit `b19a40b`, **CI #10** run `52273278362` **SUCCESS**) is **complete**. **T06** (explicit transaction-local tenant-context helpers, forced RLS policies, `licentra_dispatch` `SECURITY DEFINER` functions, and isolation tests at commit `70703cf`; CI #11 (run 52281456584, commit 70703cf): SUCCESS, reported by user. Raw logs were not independently inspected during the final closure audit. Render API deployed at `70703cf` with `/api/v1/healthz` returning `200`, while Cloudflare Pages remains at the previously recorded `1d259ce` deployment; Neon migration `0003_rls_and_dispatch_functions` applied, production catalog audit passed, and **T06-F** live pooled runtime verification passed) is **complete** (`READY FOR CLOSURE WITH LIMITATIONS` — authenticated live HTTP workflows remain deferred to **T20**, and cross-tenant production mutations were intentionally not tested against production Neon). **M1** remains **In progress** pending **T20**; no additional T06 code changes are required before **T07**. All new tenant-scoped tables added in later milestones must continue following the blueprint's forced RLS requirements.
`app.seed` is deferred until domain tables and seed specs exist.

## Verification & ₹0 CI policy

Licentra is a **public** GitHub repository running on standard GitHub-hosted `ubuntu-latest` runners only (zero repository secrets, zero connection to Neon). Standard GitHub-hosted runners for public repositories are free under GitHub's current policy. No paid fallback or payment method is permitted. If GitHub's terms change, stop and reassess rather than incur charges.

- [`.github/workflows/ci.yml`](.github/workflows/ci.yml) uses `permissions: contents: read`, remains manually triggered (`workflow_dispatch:`), and runs backend quality + PostgreSQL 17 integration tests, Docker build + smoke checks, and frontend/Functions checks.
- **First successful remote CI run:** `CI #2` (run ID `51910438171`, commit `cfcd5bb`, `workflow_dispatch`) passed on `ubuntu-latest` (`1m` total) — backend **82/82** (incl. 15 PG17 integration tests), Docker build + smoke checks, and frontend **33/33** across 3 files.
- **ADRs:** See [ADR 0002](docs/decisions/0002-public-repo-github-actions-ci.md) (supersedes only the Actions-disablement decision in [ADR 0001](docs/decisions/0001-zero-cost-local-verification.md); ADR 0001 remains unchanged).
- **Render Free** and **Cloudflare Pages Free** deploy independently through their native Git integrations (do not gate Render auto-deploy on CI checks).
- **Pre-deployment stop gates:** verify Render has no payment method attached and cannot generate billable overage. The separate Neon Free `licentra` PostgreSQL 17 project has passed direct and pooled `licentra_app` / `neondb_owner` runtime-role checks without weakening T02 security invariants (bootstrapped via plain SQL adapted from the intended role design; `scripts/bootstrap_roles.sql` remains the `psql`/CI script).

## Prerequisites

- Git
- Python `3.12`
- [`uv`](https://docs.astral.sh/uv/)
- Node.js `24` LTS (pinned in [`.node-version`](.node-version); e.g. via `fnm`)
- **Database (T02):** Native **PostgreSQL 17** on Windows (Manual service startup, currently deferred) for authoritative local role/RLS testing, or Docker Compose (`pgvector/pgvector:pg17`) as the reproducible container spec.

## Local setup (T01–T02)

1. Copy `.env.example` to `.env`:
   - PowerShell: `Copy-Item .env.example .env`
   - macOS/Linux: `cp .env.example .env`
   - Set `DATABASE_URL` to use `licentra_app` with `postgresql+psycopg://...`.
   - **Never** set `MIGRATION_DATABASE_URL` in `.env` — the API refuses to start in every profile if it is present (even empty).

2. Bootstrap PostgreSQL 17 roles (`licentra_owner`, `licentra_app`, `licentra_dispatch`, `licentra_purge`):
   - **Native PostgreSQL 17** (run as a superuser):
     ```powershell
     psql -v ON_ERROR_STOP=1 `
       -v db_name=licentra `
       -v owner_password="<owner-password>" `
       -v app_password="<app-password>" `
       -U postgres -d licentra -f scripts/bootstrap_roles.sql
     ```
   - **Docker Compose** (alternative reproducible setup):
     ```bash
     docker compose up -d db
     ```

3. Backend setup, migrations (passing `MIGRATION_DATABASE_URL` only to Alembic), and dev server:
   ```powershell
   cd api
   uv sync

   # Pass MIGRATION_DATABASE_URL only to Alembic, then remove it from the shell
   $env:MIGRATION_DATABASE_URL = "postgresql+psycopg://licentra_owner:<owner-password>@127.0.0.1:5432/licentra"
   uv run alembic upgrade head
   Remove-Item Env:MIGRATION_DATABASE_URL

   uv run uvicorn app.main:app --reload
   ```

4. Frontend dev server in a second terminal (Node 24; on Windows PowerShell without `fnm` shell hooks, prefix with `fnm exec --using=24` and use `npm.cmd`):
   ```powershell
   cd web
   fnm exec --using=24 npm.cmd ci
   fnm exec --using=24 npm.cmd run dev
   ```
   *(On macOS/Linux or shells with `fnm env` active, use plain `npm ci` and `npm run dev`.)*

Endpoints:
- `GET /api/v1/healthz` — liveness (`{"status": "ok"}`, touches no database).
- `GET /api/v1/readyz` — readiness (`200` / `503`, verifies database connectivity).

## Checks

Run these commands locally before every approved commit/push (they match [`.github/workflows/ci.yml`](.github/workflows/ci.yml), which also runs Docker build + smoke checks on `ubuntu-latest`):

```powershell
# Backend (from api/)
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run mypy app tests alembic
# Full suite (requires PostgreSQL 17 + TEST_DATABASE_URL + TEST_ADMIN_DATABASE_URL; never set MIGRATION_DATABASE_URL):
uv run pytest -v
# Unit tests only (when PostgreSQL 17 is not yet installed locally):
uv run pytest -v -m "not postgres"

# Frontend & Cloudflare Functions (from web/, Node 24; prefix with `fnm exec --using=24 npm.cmd` if needed on Windows)
npm ci
npm run lint
npm run typecheck
npm run typecheck:functions
npm run typecheck:tests
npm test
npm run build
```

For deployed database migrations, run `uv run alembic upgrade head` manually from the local machine against the separate Neon `licentra` database with `MIGRATION_DATABASE_URL` set only for that command and immediately removed afterward. Never store `MIGRATION_DATABASE_URL` in Render or Cloudflare.

`python -m app.seed` will be added and documented when domain tables and seed specs exist.
