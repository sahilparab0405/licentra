# Licentra

Creator usage-rights management platform. Spec: [docs/blueprint.md](docs/blueprint.md) (Version 2.0).

> AI reads the contract, a person confirms it, tested rules decide, and every answer shows its evidence.

## Current status

Task **T01** (repository, tooling, `AGENTS.md`, CI) and **T02** (database foundation, role bootstrap, typed config, startup role-safety check, `/api/v1/readyz`, Alembic scaffold) are implemented.
Deployment proxy, Dockerfile, and wake notice arrive in **T03**.
`app.seed` is deferred until domain tables and seed specs exist.

## Prerequisites

- Git
- Python `3.12`
- [`uv`](https://docs.astral.sh/uv/)
- Node.js `24` LTS (pinned in [`.node-version`](.node-version); e.g. via `fnm`)
- **Database (T02):** Native **PostgreSQL 17** on Windows (lightweight local option), or Docker Compose (`pgvector/pgvector:pg17`) for the reproducible container setup.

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

These match [`.github/workflows/ci.yml`](.github/workflows/ci.yml):

```powershell
# Backend (from api/)
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run mypy app tests
# Full suite (requires PostgreSQL 17 + TEST_DATABASE_URL + TEST_ADMIN_DATABASE_URL; never set MIGRATION_DATABASE_URL):
uv run pytest -v
# Unit tests only (when PostgreSQL 17 is not yet installed locally):
uv run pytest -v -m "not postgres"

# Frontend (from web/)
npm ci
npm run lint
npm run typecheck
npm test
npm run build
```

`python -m app.seed` will be added and documented when domain tables and seed specs exist.
