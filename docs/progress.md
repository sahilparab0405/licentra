# Licentra Progress

Spec: [blueprint.md](blueprint.md) (Version 2.0, 25 December 2026).

## Milestone status

| Milestone | Status | Notes |
| --- | --- | --- |
| M0 Skeleton | In progress | T01 accepted; T02 implemented locally (awaiting PG17 verification); T03 remaining |
| M1–M7 | Not started | — |

## Acceptance criteria

| ID | Status | Evidence |
| --- | --- | --- |
| M0-1 | **PARTIAL** | T01 layout/lockfiles + T02 `docker-compose.yml`, `scripts/bootstrap_roles.sql`, `scripts/init_db.sh`, and Alembic scaffold are in place. `uv run alembic upgrade head` and `python -m app.seed` are not yet verified/built (PG17 not installed locally; `app.seed` deferred until domain tables and seed specs exist). |
| M0-2 | **Local checks PASS (PG17 & remote CI pending)** | `.github/workflows/ci.yml` includes `pgvector/pgvector:pg17` service, role bootstrap, step-scoped `MIGRATION_DATABASE_URL` for Alembic, and `pytest` with `MIGRATION_DATABASE_URL` absent. Remote GitHub Actions green run awaits an approved commit/push. |
| M0-3 | Not started | T03 |
| M0-4 | **Implemented — awaiting PostgreSQL 17 execution** | `verify_runtime_role` enforces `NOSUPERUSER`, `NOBYPASSRLS`, `NOCREATEDB`, `NOCREATEROLE`, `current_user == session_user`, zero direct/transitive membership in `licentra_owner` or privileged roles, and zero ownership of `r`/`p`/`f` tables. 15 `@pytest.mark.postgres` tests are collected in `api/tests/test_db_role_safety.py`, not yet executed (PG17 not installed locally). |

## Task log

### T01 — Repository, tooling, AGENTS.md, CI (2026-12-25)

- **Audit verdict:** Accepted as-is (0 critical, 0 major findings).
- **Verified checks:** `api/` `ruff`, `mypy`, `pytest` (1 passed, 1 `StarletteDeprecationWarning`); `web/` `npm ci` (0 vulnerabilities; `eslint@9.39.5` deprecation notice), `lint`, `typecheck`, `test` (1 passed), `build`.
- **Notes:** Remote CI pending approved push; `docs/blueprint.md` and original `.docx` untouched.

### T02 — Database foundation, roles & startup safety (2026-12-25)

- **Scope completed:**
  - Dependencies (`api/pyproject.toml`, `api/uv.lock`): added `alembic 1.20.1`, `psycopg[binary] 3.3.11`, `pydantic-settings 2.16.4`, `sqlalchemy 2.1.10`; registered `postgres` pytest marker.
  - DB bootstrap: `.gitattributes` (`*.sh text eol=lf`), `docker-compose.yml` (`pgvector/pgvector:pg17`), `scripts/bootstrap_roles.sql` (idempotent top-level `psql` for `licentra_owner`, `licentra_app`, `licentra_dispatch`, `licentra_purge`; `public` schema owned by `licentra_owner`, `USAGE` only for `licentra_app`), `scripts/init_db.sh` (LF, env-supplied passwords, zero hardcoded secrets).
  - Config & DB (`api/app/core/config.py`, `api/app/core/db.py`): `pydantic-settings` profile/flag matrix, demo refusals, universal `MIGRATION_DATABASE_URL` presence rejection (even empty) in env and `.env` across all profiles, `postgresql+psycopg://` check, `prepare_threshold=None` pooler toggle, `verify_runtime_role`, `check_db_ready`.
  - Alembic (`api/alembic.ini`, `api/alembic/env.py`, `api/alembic/script.py.mako`, `api/alembic/versions/.gitkeep`): reads `MIGRATION_DATABASE_URL` strictly from env; zero fabricated revisions.
  - App & health (`api/app/main.py`): `create_app()` with mandatory `lifespan` role verification, module-level `app = create_app()` preserving `uvicorn app.main:app`, DB-independent `GET /api/v1/healthz`, DB-dependent `GET /api/v1/readyz`.
  - CI (`.github/workflows/ci.yml`): `pgvector/pgvector:pg17` service, role bootstrap step, `mypy app tests alembic`, `MIGRATION_DATABASE_URL` scoped strictly to the Alembic step, verified absent before `pytest`.
  - Tests: `test_config.py`, `test_health.py`, `test_readyz.py`, `test_db_role_safety.py` (including direct & transitive privileged memberships and test-only `file_fdw` foreign-table ownership).
  - Docs: `.env.example` (`MIGRATION_DATABASE_URL` commented out), `README.md`.
- **Verified checks (local):**
  - `api/`: `uv sync --frozen` (42 packages), `uv run ruff check .` (pass), `uv run ruff format --check .` (23 files formatted), `uv run mypy app tests alembic` (no issues in 23 source files), `uv run pytest -v -m "not postgres"` (41 passed, 15 deselected, 1 `StarletteDeprecationWarning`), `uv run alembic heads` (exit 0), `uv run pytest --collect-only -q -m postgres` (15 collected).
  - `web/` (Node `v24.24.0`): `npm run lint` (pass), `npm run typecheck` (pass), `npm test` (1 passed), `npm run build` (built in 183ms).
  - `scripts/init_db.sh`: verified LF line endings (no CR bytes).
- **Not run and why:**
  - `uv run pytest -m postgres` (15 tests in `test_db_role_safety.py`), `bootstrap_roles.sql`, and `alembic upgrade head`: **PostgreSQL 17 is not installed locally** (and Docker is deferred per decision).
  - Remote GitHub Actions CI: awaiting approved commit/push.
- **Audit corrections applied (2026-12-25):** case-insensitive `MIGRATION_DATABASE_URL` check in `config.py` with lowercase/mixed-case tests in `test_config.py`; CI `mypy` updated to include `alembic`; portable `NUL`/`/dev/null` path for `file_fdw` test; role-existence guard in `_drop_role_safely`; `.strip()` applied to `database_url` in `main.py`.
- **Unchanged:** `docs/blueprint.md`, `AGENTS.md`, `.node-version`, `.gitignore`, and all `web/` files. No commit, push, or deploy performed.
