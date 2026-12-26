# Licentra Progress

Spec: [blueprint.md](blueprint.md) (Version 2.0, 25 December 2026).

## Milestone status

| Milestone | Status | Notes |
| --- | --- | --- |
| M0 Skeleton | In progress | T01–T02 verified (`eb7f50f`); T03 committed (`855aeb2`); `M0-2` complete via remote CI (`cfcd5bb`, run `51910438171`); Render/Neon/Cloudflare live checks remaining |
| M1–M7 | Not started | — |

## Acceptance criteria

| ID | Status | Evidence |
| --- | --- | --- |
| M0-1 | **PARTIAL** | T01 layout/lockfiles + T02 `docker-compose.yml`, `scripts/bootstrap_roles.sql`, `scripts/init_db.sh`, and Alembic scaffold are verified in CI (`eb7f50f`). `python -m app.seed` is deferred until domain tables and seed specs exist. |
| M0-2 | **COMPLETE (verified in remote CI — `cfcd5bb`, run `51910438171`)** | Public-repo GitHub Actions `CI #2` (run ID `51910438171`, `workflow_dispatch`, commit `cfcd5bbf1119ccc2c4f32866643f7f37fe44fd29`, user-supplied result) succeeded on `ubuntu-latest` (`1m` total: `api` `44s`, `web` `16s`): backend **82/82 passed** (incl. 15 PG17 integration tests; `MIGRATION_DATABASE_URL` absent during `pytest`), Ruff/format/mypy passed, Docker build + smoke checks passed, and frontend **33/33 passed** across 3 files with lint/typechecks/build passed. Policy documented in [ADR 0002](decisions/0002-public-repo-github-actions-ci.md) (superseding only ADR 0001's disablement clause). |
| M0-3 | **In progress** | T03 foundation pushed at `855aeb2`; Gate 0b portable `psql 17.12` complete; Neon Free `licentra` PG17 Singapore created (Gate 2 probe pending); Render Free, Cloudflare Pages Free, `workerd` `Set-Cookie` test, and live cold-start check remain. |
| M0-4 | **PASS (verified in CI for `eb7f50f`)** | All 15 `@pytest.mark.postgres` tests in `api/tests/test_db_role_safety.py` passed against `pgvector/pgvector:pg17` in GitHub Actions CI for commit `eb7f50f` (0 skipped). |

## Task log

### T01 — Repository, tooling, AGENTS.md, CI (2026-12-25)

- **Audit verdict:** Accepted as-is (0 critical, 0 major findings).
- **Verified checks:** `api/` `ruff`, `mypy`, `pytest` (1 passed, 1 `StarletteDeprecationWarning`); `web/` `npm ci` (0 vulnerabilities; `eslint@9.39.5` deprecation notice), `lint`, `typecheck`, `test` (1 passed), `build`.
- **Notes:** T01/T02 baseline pushed as commit `eb7f50f` to `origin/main`; `docs/blueprint.md` and original `.docx` untouched.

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
  - `uv run pytest -m postgres` (15 tests in `test_db_role_safety.py`), `bootstrap_roles.sql`, and `alembic upgrade head` locally: **PostgreSQL 17 is not installed locally** (and Docker is deferred per decision); later executed in GitHub Actions CI for commit `eb7f50f`.
- **Audit corrections applied (2026-12-25):** case-insensitive `MIGRATION_DATABASE_URL` check in `config.py` with lowercase/mixed-case tests in `test_config.py`; CI `mypy` updated to include `alembic`; portable `NUL`/`/dev/null` path for `file_fdw` test; role-existence guard in `_drop_role_safely`; `.strip()` applied to `database_url` in `main.py`.
- **Unchanged:** `docs/blueprint.md`, `AGENTS.md`, `.node-version`, `.gitignore`, and all `web/` files.
- **Verified CI (commit `eb7f50f`, pushed to `origin/main`):** Backend GitHub Actions passed — 56/56 tests, 0 skipped, including 15 PostgreSQL 17 integration tests (verified by user-supplied GitHub Actions log). Frontend lint, typecheck, test, and build passed locally; remote frontend CI success remains unconfirmed without an inspected log.

### T03-A — Backend proxy security (2026-12-25)

- **Scope completed (5 files only):**
  - `api/app/core/config.py`: added optional `proxy_shared_secret: SecretStr | None = None`; optional in `local` (enforced if set, whitespace-only rejected), mandatory and non-empty after stripping in `demo` and `full`.
  - `api/app/main.py`: added request-level `proxy_auth_middleware` running before routing; exempts only exact `GET /api/v1/healthz`; enforces `X-Proxy-Secret` via `hmac.compare_digest` on all other routes (incl. `POST /api/v1/healthz`, trailing-slash/alt health paths, `/api/v1/readyz`, `/docs`, `/redoc`, `/openapi.json`, `/`, unknown paths), returning `403 {"error": "forbidden"}`; resets `request.state.client_ip = None` on every request and populates it from `X-Client-IP` only after secret verification (never on exempt `GET /api/v1/healthz`, never reading `X-Forwarded-For`, `X-Real-IP`, or `Forwarded`).
  - `api/tests/test_config.py`: updated `demo`/`full` fixtures and added missing, empty, whitespace-only, padded, and valid `proxy_shared_secret` tests across all three profiles plus secret redaction (13 test functions, 46 collected parametrized executions).
  - `api/tests/test_proxy_auth.py`: covers all 12 required proxy-auth and trusted client-IP scenarios plus padded-secret normalization and `local` profile with secret configured (9 test functions, 16 collected parametrized executions; previously 7 functions / 14 executions).
  - `docs/progress.md`: recorded user-supplied `eb7f50f` backend CI log, frontend local-vs-remote evidence status, and T03-A status (T03 and M0-3 are **not** complete).
- **Verified checks (local, from `api/`):**
  - `uv run ruff check .` (pass)
  - `uv run ruff format --check .` (24 files already formatted)
  - `uv run mypy app tests alembic` (no issues in 24 source files)
  - `uv run pytest -v -m "not postgres"` (67 passed, 15 deselected, 1 warning: `StarletteDeprecationWarning` on `httpx` vs `httpx2`; 38 test functions / 82 total collected executions across `api/tests/`)
- **Not run and why:** PostgreSQL 17 integration tests (15 deselected locally; awaiting next push to CI). Frontend checks not re-run (`web/` untouched).
- **Unchanged:** Dockerfile, frontend, Cloudflare Functions, DB bootstrap scripts, `db.py`, `docs/blueprint.md`, `AGENTS.md`. No commit, push, or deploy performed.

### T03-B — Production Docker runtime (2026-12-25)

- **Scope completed (3 files only):**
  - `api/Dockerfile`: single-stage `python:3.12-slim` image copying pinned `ghcr.io/astral-sh/uv:0.14.0`, installing locked runtime dependencies via `uv sync --frozen --no-dev --no-install-project`, copying only `app/`, running as non-root `appuser`, exposing `10000`, starting `exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1` (no `--proxy-headers`, no `--reload`, no secrets).
  - `api/.dockerignore`: excludes `.venv/`, caches, `tests/`, `alembic/`, `alembic.ini`, `.env` / `.env.*`, `.git/`, metadata, and docs while retaining `pyproject.toml`, `uv.lock`, and `app/`.
  - `docs/progress.md`: recorded T03-B status (T03 and M0-3 remain **In progress**).
- **Verified checks (local):**
  - Static assertions on `api/Dockerfile` and `api/.dockerignore`: PASS (LF endings, no CR bytes).
  - `uv run ruff check .`: PASS.
  - `uv run ruff format --check .`: PASS (24 files already formatted).
  - `uv run mypy app tests alembic`: PASS (no issues in 24 source files).
  - `uv run pytest -v -m "not postgres"`: 67 passed, 15 deselected, 1 warning (`StarletteDeprecationWarning` on `httpx` vs `httpx2`).
- **Not run and why:** Actual `docker build` and image-config inspection — **Docker is not installed locally** (do not install per boundary); pending CI/Docker host verification.
- **Unchanged:** backend application/config code, `docker-compose.yml`, DB bootstrap scripts, frontend, Cloudflare Functions, `docs/blueprint.md`, `AGENTS.md`. No commit, push, or deploy performed.

### T03-C — Cloudflare Pages API proxy (2026-12-25)

- **Scope completed:**
  - `web/functions/api/[[path]].ts`: server-side `/api/*` Pages Function reading canonical `API_UPSTREAM_URL` and `PROXY_SHARED_SECRET` (no fallback); validates HTTPS origin (allowing `http://` only for `localhost`, `127.0.0.1`, `::1`, `[::1]`); enforces `incomingUrl.pathname.startsWith("/api/")` and `targetUrl.origin === parsedOrigin.origin` (generic `400 {"error":"invalid_request"}` otherwise); forwards method, full path, query string, body (non-`GET`/`HEAD`), and legitimate headers/cookies (incl. `Authorization`) with `redirect: "manual"`; strips spoofed proxy/client-IP headers and static + dynamic `Connection` hop-by-hop headers; injects `X-Proxy-Secret` and `X-Client-IP` (exclusively from `CF-Connecting-IP`); fails visibly with `TypeError` if `Headers.prototype.getSetCookie()` is unavailable and preserves multiple `Set-Cookie` headers individually; passes `null` body for `204`/`205`/`304`; strips upstream `x-proxy-secret` and hop-by-hop headers; returns generic `500`/`502` JSON on misconfiguration or upstream failure.
  - `web/public/_routes.json`: restricts Pages Function execution strictly to `["/api/*"]` (copied to `web/dist/_routes.json` by Vite).
  - `web/functions/tsconfig.json`: strict isolated TypeScript config using `@cloudflare/workers-types` (dev-only).
  - `web/tests/tsconfig.json`: strict isolated TypeScript config for `web/tests/` using `@cloudflare/workers-types` and `resolveJsonModule: true` (zero extra dependencies).
  - `web/package.json`, `web/package-lock.json`: added `@cloudflare/workers-types` devDependency and `typecheck:functions` + `typecheck:tests` scripts.
  - `web/tests/proxy.test.ts`: deterministic Node-environment Vitest suite (24 tests) covering `POST`/`GET`/`HEAD` forwarding, `Authorization`, cookies, header/IP stripping, dynamic hop-by-hop headers, `CF-Connecting-IP`, trailing-slash origin, `302` `Location`, `204` null body, missing `getSetCookie()` failure, localhost IPv4/hostname/IPv6 `http://`, invalid/missing/whitespace config `500`, non-`/api/` pathname `400`, upstream error `502`, multiple `Set-Cookie` preservation, and `_routes.json` scoping via JSON import. (Placed outside `web/functions/` so Pages does not treat it as a route.)
- **Verified checks (local, from `web/`, Node `v24.24.0`):**
  - `npm ci`: PASS (238 packages, 0 vulnerabilities; unchanged `eslint@9.39.5` deprecation notice).
  - `npm run lint`: PASS.
  - `npm run typecheck`: PASS.
  - `npm run typecheck:functions`: PASS.
  - `npm run typecheck:tests`: PASS.
  - `npm test`: PASS (2 test files, 25 passed: `tests/proxy.test.ts` 24 + `src/app/App.test.tsx` 1).
  - `npm run build`: PASS (`216ms`; `dist/_routes.json` present; 0 hits for `PROXY_SHARED_SECRET` / `API_UPSTREAM_URL` / `API_ORIGIN` in `dist/`).
- **Audit corrections applied (2026-12-25):** standardised `API_ORIGIN` → `API_UPSTREAM_URL` (no fallback); added explicit `/api/` pathname and `targetUrl.origin` checks; added `204`/`205`/`304` null-body guard; replaced silent `getSetCookie()` fallback with explicit `TypeError`; added `web/tests/tsconfig.json` and `typecheck:tests` (zero new dependencies via JSON import of `_routes.json`); expanded `proxy.test.ts` from 13 → 24 tests.
- **Unchanged:** backend Python code, `Dockerfile`, `.dockerignore`, `docs/blueprint.md`, `AGENTS.md`, `.env.example`. No commit, push, or deploy performed.

### T03-D — Frontend server-wake notice (2026-12-25)

- **Scope completed (zero new dependencies, plain CSS):**
  - `web/src/api/health.ts`: same-origin `GET /api/v1/healthz` helper (`cache: "no-store"`, `AbortSignal`), requiring HTTP `200` and JSON `{"status":"ok"}`, plus shared retry constants (`WAKE_NOTICE_DELAY_MS = 2_500`, `REQUEST_TIMEOUT_MS = 10_000`, `RETRY_DELAYS_MS = [2_000, 4_000, 6_000, 8_000, 10_000]`, `MAX_ATTEMPTS = 10`, `MAX_CYCLE_DURATION_MS = 90_000`) and `getRetryDelayMs`.
  - `web/src/components/ServerWakeNotice.tsx`: accessible (`role="status"`, `aria-live="polite"`, text-first, non-colour-only) wake notice staying hidden during the first `2.5s`, showing `"Waking the demo server, about a minute"` thereafter while pending/retrying, retrying with stepped delays (`2, 4, 6, 8, 10s`), capped at `10` attempts and `90s` per cycle, stopping immediately on HTTP `200` `{"status":"ok"}` (no keep-alive pings), offering manual `Retry` to start a fresh bounded cycle, and aborting in-flight requests / clearing all timers on unmount.
  - `web/src/app/App.tsx`, `web/src/app/App.test.tsx`, `web/src/index.css`: wired `<ServerWakeNotice />`, plain CSS styles, and stubbed `fetch` wrapped in `act(...)`.
  - `web/src/components/ServerWakeNotice.test.tsx`: 8 deterministic fake-timer Vitest tests covering `<2.5s` hidden / `>=2.5s` visible, stop on `200` ok, `2/4/6/8/10s` delay sequence, `10`-attempt cap, `90s` duration cap, manual Retry fresh cycle, unmount abort & timer cleanup, and non-200 / network error / HTML `200` / non-ok JSON rejection.
- **Verified checks (local, from `web/`, Node `v24.24.0`):**
  - `npm ci`: PASS (238 packages, 0 vulnerabilities; unchanged `eslint@9.39.5` deprecation notice). *(Run prior to moving constants from `ServerWakeNotice.tsx` into `health.ts` and wrapping `App.test.tsx` in `act(...)`; `package.json` and `package-lock.json` unchanged.)*
  - `npm run lint`: PASS (0 errors, 0 warnings).
  - `npm run typecheck`: PASS.
  - `npm run typecheck:functions`: PASS.
  - `npm run typecheck:tests`: PASS.
  - `npm test`: PASS (3 test files, 33 passed: `tests/proxy.test.ts` 24 + `src/app/App.test.tsx` 1 + `src/components/ServerWakeNotice.test.tsx` 8; 0 stderr warnings).
  - `npm run build`: PASS (`173ms`).
- **Unchanged:** backend Python code, Docker files, Cloudflare Functions, `package.json`, `package-lock.json`, `.env.example`, `docs/blueprint.md`, `AGENTS.md`. No commit, push, or deploy performed.

### T03-E — Permanent ₹0 verification & CI redesign (2026-12-25)

- **Scope completed (4 files only):**
  - `.github/workflows/ci.yml`: replaced `push`/`pull_request` triggers with `workflow_dispatch:` only; added permanent ₹0 policy comment; added `npm run typecheck:functions` and `npm run typecheck:tests` to the `web` reference job; preserved `api` job verbatim.
  - `docs/decisions/0001-zero-cost-local-verification.md`: ADR documenting private repo + disabled Actions, approved `M0-2` permanent ₹0 local-verification deviation (leaving `docs/blueprint.md` untouched), independent Render/Cloudflare Git deploys, preserved DB roles/invariants, Render no-payment/no-billable-usage gate, Neon Free limits & runtime-role compatibility probe stop gate, and deferred items (native PG17 install, `scripts/verify_local.ps1`, T25 `maintenance.yml`).
  - `README.md`: updated status, permanent ₹0 local-verification policy, `mypy app tests alembic`, `typecheck:functions`, `typecheck:tests`, manual local Alembic migration note, independent Render/Cloudflare deployment notes, and ADR link.
  - `docs/progress.md`: updated `M0-2`/`M0-3`, fixed stale wording referencing only T03-A, and recorded T03-E verification results.
- **Verified checks (local, Windows):**
  - Backend (`api/`): `uv sync --frozen` (42 packages, 289ms), `uv run ruff check .` (pass), `uv run ruff format --check .` (24 files already formatted), `uv run mypy app tests alembic` (no issues in 24 source files), `uv run pytest -v -m "not postgres"` (**67 passed**, 15 deselected, 1 `StarletteDeprecationWarning` on `httpx` vs `httpx2`, `2.02s`), `uv run pytest --collect-only -q -m postgres` (`15/82` collected, `0.96s`).
  - Frontend (`web/`, Node 24 via `fnm`): `npm run lint` (pass, 0 warnings), `npm run typecheck` (pass), `npm run typecheck:functions` (pass), `npm run typecheck:tests` (pass), `npm test` (**3 files / 33 passed**: `tests/proxy.test.ts` 24 + `src/app/App.test.tsx` 1 + `src/components/ServerWakeNotice.test.tsx` 8, `20.61s`), `npm run build` (`1.15s`).
- **Not run and why:**
  - `uv run pytest -m postgres` (15 tests): **native PostgreSQL 17 installation is deferred** per approval.
  - `docker build ./api`: **Docker is not installed locally** (deferred; Render Free will build `api/Dockerfile` on deployment).
  - `npm ci`: skipped because `web/package.json` and `web/package-lock.json` were untouched in T03-E (`node_modules` already synced).
  - GitHub Actions: intentionally **not** run (permanent ₹0 policy; disabled at repository level for `sahilparab0405/licentra`).
- **Unchanged:** `docs/blueprint.md`, `AGENTS.md`, `api/app/*`, `api/Dockerfile`, `api/.dockerignore`, `web/src/*`, `web/functions/*`, `web/package.json`, `web/package-lock.json`, `docker-compose.yml`, `scripts/*`. No `scripts/verify_local.ps1` created. No installs, external account changes, DB connections, migrations, staging, commits, pushes, or deployments performed.

### T03-E (update) — Public-repo CI hardening & Docker verification (2026-12-26)

- **Context:** Licentra is now a **public** GitHub repository with GitHub Actions enabled on standard `ubuntu-latest` runners. Standard GitHub-hosted runners for public repositories are free under GitHub's current policy. No paid fallback or payment method is permitted. If GitHub's terms change, stop and reassess rather than incur charges. See [ADR 0002](decisions/0002-public-repo-github-actions-ci.md) (superseding only ADR 0001's disablement clause; [ADR 0001](decisions/0001-zero-cost-local-verification.md) remains unchanged).
- **Scope completed (3 files only):**
  - `.github/workflows/ci.yml`: kept `workflow_dispatch:` as sole trigger; added `permissions: contents: read`; preserved all `api` (PostgreSQL 17, step-scoped `MIGRATION_DATABASE_URL`, Ruff, format, mypy, pytest) and `web` (Node 24, `npm ci`, lint, typecheck, `typecheck:functions`, `typecheck:tests`, test, build) steps; confirmed both jobs run on `ubuntu-latest`; appended `docker build -t licentra-api:ci ./api` and secret-free Docker smoke checks (`Config.User` non-root, `Config.Cmd` single-worker/`--workers[ =]1([^0-9]|$)`/`-F '${PORT:-10000}'`/0.0.0.0 and no `--proxy-headers`/`--reload`, case-insensitive check for sensitive keys in `Config.Env`, `id -u != 0`, `/app/app/main.py` present, `/app/tests`/`/app/alembic`/`/app/alembic.ini`/any nested `.env*` absent, `import app.main` succeeds without DB/secrets).
  - `README.md`: updated current status and verification section for public-repo `ubuntu-latest` CI (still `workflow_dispatch`-only) and referenced [ADR 0002](decisions/0002-public-repo-github-actions-ci.md).
  - `docs/progress.md`: updated `M0-2`/`M0-3` honestly (CI **not** claimed green until a real run succeeds) and recorded fresh local check results.
- **Verified checks (local, Windows):**
  - Backend (`api/`): `uv sync --frozen` (42 packages, 251ms), `uv run ruff check .` (pass), `uv run ruff format --check .` (24 files formatted), `uv run mypy app tests alembic` (no issues in 24 source files), `uv run pytest -v -m "not postgres"` (**67 passed**, 15 deselected, 1 `StarletteDeprecationWarning` on `httpx` vs `httpx2`, `2.45s`), `uv run pytest --collect-only -q -m postgres` (`15/82` collected, `1.51s`).
  - Frontend (`web/`, Node 24 via `fnm`): `npm ci` (238 packages, 0 vulnerabilities; `eslint@9.39.5` deprecation notice), `npm run lint` (pass), `npm run typecheck` (pass), `npm run typecheck:functions` (pass), `npm run typecheck:tests` (pass), `npm test` (**3 files / 33 passed**: `tests/proxy.test.ts` 24 + `src/app/App.test.tsx` 1 + `src/components/ServerWakeNotice.test.tsx` 8, `3.07s`), `npm run build` (`242ms`).
  - Workflow YAML (`pyyaml`): `ON_TRIGGERS=['workflow_dispatch']`, `PERMISSIONS={'contents': 'read'}`, `JOB=api RUNS_ON=ubuntu-latest STEPS=12`, `JOB=web RUNS_ON=ubuntu-latest STEPS=9`.
- **Not run and why:**
  - `docker build -t licentra-api:ci ./api` and smoke checks: **Docker is not installed locally** (`DOCKER_FOUND=FALSE`); will run on `ubuntu-latest` after approved publication and manual workflow trigger.
  - `uv run pytest -m postgres` (15 tests): **PostgreSQL Server is not installed locally** (`PG_SERVICES=NONE`; Gate 0b installed portable `psql 17.12` CLI only); will run in `ci.yml` on `ubuntu-latest` after approved publication and manual trigger.
  - GitHub Actions: intentionally **not** triggered in this task.
- **Unchanged:** `docs/blueprint.md`, `AGENTS.md`, `docs/decisions/0001-zero-cost-local-verification.md`, `api/Dockerfile`, `api/.dockerignore`, `api/app/*`, `api/tests/*`, `web/*`, `scripts/*`, `docker-compose.yml`. No staging, commit, push, deployment, or cloud action performed.

### T03-E (remote verification) — First successful public-repo CI run (2026-12-26)

- **Source of evidence:** User-supplied GitHub Actions result (distinct from local Windows checks above).
- **Run details:**
  - Repository: `sahilparab0405/licentra` · Branch: `main`
  - Commit: `cfcd5bbf1119ccc2c4f32866643f7f37fe44fd29` (`cfcd5bb`)
  - Workflow: `CI #2` · Run ID: `51910438171` · Trigger: `workflow_dispatch` (manual)
  - Overall result: **Success** (`1m` total — `api` job: Success in `44s`; `web` job: Success in `16s`)
- **Remote CI checks passed:**
  - Backend (`api`, `ubuntu-latest`): Ruff lint & format, `mypy app tests alembic`, `MIGRATION_DATABASE_URL` verified absent during `pytest`, **82 passed, 0 failed** (including all **15** PostgreSQL 17 integration tests).
  - Docker (`api`, `ubuntu-latest`): production image build (`licentra-api:ci`) passed; smoke checks passed (non-root execution, single-worker startup command, sensitive environment configuration, excluded files, and `app.main` import without DB credentials or secrets).
  - Frontend (`web`, `ubuntu-latest`): ESLint, all TypeScript checks (`typecheck`, `typecheck:functions`, `typecheck:tests`), **33 passed across 3 files**, and production Vite build passed.
- **Informational follow-ups (non-blocking):**
  - Starlette `httpx` deprecation warning in `starlette.testclient`.
  - GitHub Actions Node.js 20 deprecation warnings on existing workflow action versions.
- **Outstanding:** `M0-3` (Render Free, Neon Gate 2 probe, Cloudflare Pages Free, `workerd` multi-`Set-Cookie` test, live cold-start check) and `M0-4` remain **not** marked complete in this update.
