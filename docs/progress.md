# Licentra Progress

Spec: [blueprint.md](blueprint.md) (Version 2.0, 25 December 2026).

## Milestone status

| Milestone | Status | Notes |
| --- | --- | --- |
| M0 Skeleton | In progress | T01–T02 verified (`eb7f50f`); T03 committed (`855aeb2`); `M0-2` complete via remote CI (`cfcd5bb`, run `51910438171`); T03 Gate 2 (Neon) PASS; `M0-3` live cold-start evidence recorded (`M0-1` `app.seed` deferred) |
| M1 Identity & tenancy | In progress | **T04 COMPLETE** (initially deployed at `1d259ce`, live `401`/`403` verified; live authenticated workflows deferred to T20). **T05 COMPLETE** (T05-B RBAC `8c3cc5b`, T05-C schema `0002` applied on Neon, T05-D workflows `b19a40b` green in CI #10). **T06 COMPLETE** (CI #11 (run 52281456584, commit 70703cf): SUCCESS, reported by user. Raw logs were not independently inspected during the final closure audit. Render API deployed at `70703cf`; Cloudflare Pages remains at `1d259ce`; Neon `0003` applied + catalog & T06-F pooled runtime verified; no further T06 code changes required before T07). **M1** remains in progress pending **T20** live authenticated verification. |
| M2 Catalog and assets | In progress | **T07 COMPLETE (CI only — `1928dea`, `f595b5a`)**: tenant-scoped brands, creators, campaigns, campaign-creator linking, agreement records, audit events, cursor pagination, composite tenant-aware FKs, forced RLS, and PG17 integration tests. GitHub Actions CI #12 (`1928dea`) and CI #13 (`f595b5a`) succeeded (user-reported; raw logs were not independently inspected). Production Neon migration `0004_catalog_agreements_audit` and T07 deployment are **pending**. **M2** remains in progress because **T08** / `M2-1` remains. |
| M3–M7 | Not started | — |

## Acceptance criteria

| ID | Status | Evidence |
| --- | --- | --- |
| M0-1 | **PARTIAL** | T01 layout/lockfiles + T02 `docker-compose.yml`, `scripts/bootstrap_roles.sql`, `scripts/init_db.sh`, and Alembic scaffold are verified in CI (`eb7f50f`). `python -m app.seed` is deferred until domain tables and seed specs exist. |
| M0-2 | **COMPLETE (verified in remote CI — `cfcd5bb`, run `51910438171`)** | Public-repo GitHub Actions `CI #2` (run ID `51910438171`, `workflow_dispatch`, commit `cfcd5bbf1119ccc2c4f32866643f7f37fe44fd29`, user-supplied result) succeeded on `ubuntu-latest` (`1m` total: `api` `44s`, `web` `16s`): backend **82/82 passed** (incl. 15 PG17 integration tests; `MIGRATION_DATABASE_URL` absent during `pytest`), Ruff/format/mypy passed, Docker build + smoke checks passed, and frontend **33/33 passed** across 3 files with lint/typechecks/build passed. Policy documented in [ADR 0002](decisions/0002-public-repo-github-actions-ci.md) (superseding only ADR 0001's disablement clause). |
| M0-3 | **COMPLETE (live cold-start; T04 at `1d259ce`, Render API at `70703cf`)** | T03 initially deployed at `https://licentra-8w3.pages.dev` (`licentra-api.onrender.com`, commit `654afd1`). Live `M0-3` cold-start check (2026-12-27) confirmed homepage/assets `200`, proxy reaching sleeping Render (`502`/`503` HTML `"Application loading"`), no crash, wake notice with automatic retries and `Retry` button, and `0` console errors; warm `/api/v1/healthz` (`{"status":"ok"}`), `/api/v1/readyz` (`ready`), and local `workerd` multi-`Set-Cookie` forwarding were previously reported passing (not rerun during the cold-start snapshot). Render Free and Cloudflare Pages Free were deployed at commit `1d259ce` (T04); Render Free (`licentra-api`) subsequently deployed commit `70703cf` (T06), while Cloudflare Pages Free remains at the previously recorded `1d259ce` deployment. |
| M0-4 | **PASS (CI + Neon Gate 2)** | All 15 `@pytest.mark.postgres` tests in `api/tests/test_db_role_safety.py` passed against `pgvector/pgvector:pg17` in GitHub Actions CI for commit `eb7f50f` (0 skipped) and again in `CI #2` (`cfcd5bb`, run `51910438171`). On Neon Free PG17 (`licentra`, where superuser/`file_fdw` tests cannot run), unchanged `verify_runtime_role()` accepted `licentra_app` and rejected `neondb_owner` in both direct and pooled modes (T03 Gate 2 Phases 2A–2B below) and again passed after migration `0001_identity_and_rate_limits`. |
| M1-1 | **COMPLETE (T04 + T05 verified in CI; live login/logout deferred to T20)** | **T04** complete (`2718f19`–`1d259ce`, initially deployed at `1d259ce`, live `401 unauthenticated` and `403 registration_disabled` verified; live login/session/logout deferred to T20). **T05-B** pure RBAC engine (`8c3cc5b`, 150 tests covering all 35 matrix cells, `admin` vs `owner`, `is_demo` overrides). **T05-C** migration `0002_orgs_memberships_invites` (`8c3cc5b`, `a3a12d0`, CI #9 run `52253450447` green; applied & verified on Neon PG17 `neondb`). **T05-D** Checkpoints 1–4 (`b19a40b6230576c41f7bcd94718f16954d9da4b4`, CI #10 run `52273278362` **SUCCESS**, `1m 17s`, frontend 4 files / 48 tests passed): org/membership/invite APIs, atomic registration default org, `switch-org`, `FOR UPDATE` last-owner & stale-actor-role guards, atomic single-use invite consumption with rollback, and PG17 integration tests. (T06 is tracked in `M1-2`–`M1-4` below.) |
| M1-2 | **COMPLETE (T06 — `70703cf`, Neon `0003` catalog-verified)** | `test_catalog_rls_policies_and_dispatch_privileges` checks `ENABLE` + `FORCE ROW LEVEL SECURITY` and policies for `organizations` and every `org_id` table (`memberships`, `invites`). CI #11 (run 52281456584, commit 70703cf): SUCCESS, reported by user. Raw logs were not independently inspected during the final closure audit. Production Neon catalog audit passed. Future tenant-scoped tables in later milestones must continue following these RLS requirements. |
| M1-3 | **COMPLETE FOR T06 TABLES/ROUTES (`70703cf`; live auth deferred to T20)** | Raw SQL & API cross-tenant isolation tests as `licentra_app` in `test_rls_isolation_db.py` and `test_orgs_service_db.py`; CI #11 (run 52281456584, commit 70703cf): SUCCESS, reported by user. Raw logs were not independently inspected during the final closure audit. Live Neon missing-context `SELECT`s and `list_organization_ids()` denial passed in **T06-F**. Cross-tenant mutations were intentionally not tested against production Neon, and authenticated live HTTP workflows remain deferred to **T20**. |
| M1-4 | **COMPLETE (`70703cf`, CI #11 run `52281456584` user-reported + T06-F live Neon pooled)** | `test_pool_size_one_context_resets_after_commit_rollback_and_exception` verified with `pg_backend_pid()` reuse in CI #11 (run 52281456584, commit 70703cf): SUCCESS, reported by user. Raw logs were not independently inspected during the final closure audit. **T06-F** live pooled Neon verification as `licentra_app` confirmed `reset_after_commit=PASS`, `reset_after_rollback=PASS`, `reset_after_exception=PASS`, `reset_after_next_tx=PASS`, `distinct_backend_pids=1`, `same_backend_pid_observed=True`, `VERIFY_EXIT_CODE=0`, and `DATABASE_URL_RESTORED_EXACT=True` (zero persistent writes). |
| M2-2 | **COMPLETE IN CI (`1928dea`, `f595b5a`; production Neon pending)** | Composite tenant-aware FKs across `campaigns`, `campaign_creators`, and `agreements` (`test_m2_2_composite_foreign_keys_reject_cross_tenant_links`) plus forced RLS and privilege tests (`test_catalog_agreements_audit_db.py`, `test_catalog_links_db.py`). GitHub Actions CI #12 (`1928dea`) and CI #13 (`f595b5a`): SUCCESS, reported by user (raw logs were not independently inspected). Production Neon migration `0004_catalog_agreements_audit` and T07 deployment remain pending; no production validation is claimed. |
| M2-3 | **COMPLETE IN CI (`1928dea`, `f595b5a`; production Neon pending)** | Append-only `audit_events` (`SELECT, INSERT` only for `licentra_app`; zero `PUBLIC` grants) with atomic mutation-shared writes and bidirectional rollback tests (`test_m2_3_audit_immutability_and_bidirectional_transaction_rollback`). GitHub Actions CI #12 (`1928dea`) and CI #13 (`f595b5a`): SUCCESS, reported by user (raw logs were not independently inspected). Production Neon migration `0004_catalog_agreements_audit` and T07 deployment remain pending; no production validation is claimed. |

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
- **Outstanding (at the time of this update):** `M0-3` (Render Free, Neon Gate 2 probe, Cloudflare Pages Free, `workerd` multi-`Set-Cookie` test, live cold-start check) and `M0-4` were not updated in the `cfcd5bb` CI documentation pass itself. *(T03 Gate 2 was subsequently verified and recorded below; `M0-3` remains in progress.)*

### T03 Gate 2 — Neon runtime-role & pooled transaction verification (2026-12-26)

- **Overall verdict:** **PASS** (documentation closed here; `M0-3` remains **In progress**).
- **Source of evidence:** Previously executed live verification runs (Phases 2A–2C) against Neon Free PostgreSQL 17 (`licentra`, branch `production`, database `neondb`, `sslmode=require`, `postgresql+psycopg`). Tests were **not** rerun during the final read-only acceptance review.
- **Bootstrap & privilege notes:**
  - The Neon bootstrap was performed using **plain PostgreSQL SQL** adapted from the intended role design (not by directly executing `scripts/bootstrap_roles.sql`, which contains `psql` meta-commands and remains the `psql`/CI script).
  - Verified state: `licentra_owner` owns `public` (schema `USAGE` + `CREATE`, no DB `CREATE`); `licentra_app` has DB `CONNECT` and schema `USAGE` only (no `CREATE`, zero owned tables); `PUBLIC` has neither `USAGE` nor `CREATE`; Licentra roles have zero memberships in other roles; temporary ownership-transfer membership was revoked.
  - `neondb_owner` retains **effective schema `USAGE`** (without `CREATE`) via the special `pg_database_owner` relationship.
  - The full superuser/`file_fdw` suite in `api/tests/test_db_role_safety.py` was **not** run on Neon Free (unsupported by managed permissions); authoritative superuser/FDW verification remains in CI `pgvector/pgvector:pg17`.
- **Phase 2A — Direct connection (`ep-twilight-moon-brsrj9wc.c-6.ap-southeast-1.aws.neon.tech:5432/neondb`):**
  - `licentra_app` connected, passed unchanged `verify_runtime_role()`, and `check_db_ready()` returned `True`.
  - `neondb_owner` connected and was rejected by `UnsafeDatabaseRoleError` at `_ROLE_FLAGS_SQL` for disallowed attributes: `rolbypassrls`, `rolcreatedb`, `rolcreaterole`.
  - `MIGRATION_DATABASE_URL` verified absent; engines disposed and temporary credential references cleared.
- **Phase 2B — Pooled connection (`ep-twilight-moon-brsrj9wc-pooler.c-6.ap-southeast-1.aws.neon.tech:5432/neondb`, `disable_prepared_statements=True`):**
  - Live `psycopg` `prepare_threshold=None` verified on both connections.
  - `licentra_app` connected, passed unchanged `verify_runtime_role()`, and `check_db_ready()` returned `True`.
  - `neondb_owner` connected and was rejected by `UnsafeDatabaseRoleError` at `_ROLE_FLAGS_SQL` (`rolbypassrls`, `rolcreatedb`, `rolcreaterole`, before `_PRIVILEGED_MEMBERSHIPS_SQL`).
  - `MIGRATION_DATABASE_URL` verified absent; engines disposed and temporary credential references cleared.
- **Phase 2C — Pooled transaction-local reset (`-pooler` host, `licentra_app`, `prepare_threshold=None`, `pool_size=1`, `max_overflow=0`, `pool_pre_ping=True`):**
  - Parameterized `SELECT set_config(:setting_name, :setting_value, true)` was used for `app.org_id` and `app.user_id`.
  - Both values were visible inside the active transaction and reset to empty strings (`''`) in the next transaction after both `COMMIT` and `ROLLBACK`.
  - Backend PID `4413` was reused across every transaction in both tests.
  - Empty-string reset behaviour is expected for custom GUCs in PostgreSQL and is handled by the blueprint expression `NULLIF(current_setting('app.org_id', true), '')::uuid`.
  - `MIGRATION_DATABASE_URL` verified absent; no open transactions remained; engines disposed and credential references cleared. Zero persistent DB writes occurred.
- **Not yet completed / out of Gate 2 scope:**
  - `M0-3`: Render Free, Cloudflare Pages Free, `workerd` multi-`Set-Cookie` test, and live cold-start wake-notice verification remain pending.
  - M1 (`T04–T06`): Alembic migrations, application `after-begin` tenant-context hook, forced RLS policies, `SECURITY DEFINER` functions, cross-tenant isolation tests, and application-transaction pool-reuse isolation tests have not started.

### T03 M0-3 — Live cold-start investigation (2026-12-27)

- **Scope:** Read-only live investigation of `https://licentra-8w3.pages.dev` (`654afd1`, Render Free `licentra-api.onrender.com`). No files, cloud settings, or deployments changed.
- **Verified cold-start evidence:**
  - Cloudflare Pages homepage (`/`) and built assets (`index-Ce0am0ng.css`, `index-D-gBK3sR.js`) returned HTTP `200`.
  - Render was sleeping during the observation; the Cloudflare proxy received initial `502` responses and subsequent `503` Render `"Application loading"` HTML responses on `/api/v1/healthz` and `/api/v1/readyz`.
  - The frontend handled those responses without crashing, displayed the wake notice (`"Status: Waking the demo server, about a minute"`), performed automatic retries (observed at attempt `3` of `10`), and exposed the `Retry` button.
  - Zero React/browser console errors were observed, and no deployment configuration defect was identified (the minimal page reflects the M0 placeholder shell).
- **Attribution note:** Warm `200` proxy responses (`/api/v1/healthz` `{"status":"ok"}`, `/api/v1/readyz` `ready`) and the local ephemeral `workerd` multi-`Set-Cookie` check are previously reported results and were not rerun during this cold-start snapshot (which ended mid-wake).
- **Scope boundary:** M1–M9 product features remain unstarted.

### T04-A — Security foundation (2026-12-27, commit `2718f19`)

- **Scope completed:**
  - Added `argon2-cffi` (Argon2id, `Type.ID`) to `api/pyproject.toml` and `api/uv.lock`.
  - `api/app/core/security.py`: Argon2id hashing/verification/dummy verification/rehash check, 32-byte CSPRNG opaque token generation and SHA-256 hashing, HMAC-SHA256 rate-limit key hashing, session-bound CSRF generation and constant-time verification, strict `Origin` normalization/matching, and matching session/CSRF cookie creation and deletion helpers (`HttpOnly`, `SameSite=Lax`, `Secure` in `demo`/`full`).
  - `api/app/core/errors.py`: RFC 9457/7807 `application/problem+json` error handling including `ProblemError`, `StarletteHTTPException`, and `RequestValidationError` with stable error codes and no sensitive details leaked.
  - `api/app/core/config.py`: `SECRET_KEY` validation (`>= 32` characters required in `demo` and `full`, whitespace-only rejected, redacted as `SecretStr`).
  - Tests: `api/tests/test_security.py`, updated `api/tests/test_config.py` and `api/tests/test_proxy_auth.py`.

### T04-B — Database foundation & rate limiting (2026-12-27, commit `2718f19`)

- **Scope completed:**
  - `api/app/core/db.py`, `api/app/modules/identity/models.py`: SQLAlchemy `Base`, `User` (`citext` unique email via `uq_users_email`), and `Session` (SHA-256 `token_hash`, nullable `active_org_id` with FK deferred to T05, FK cascade to `users`, indexes on `user_id` and `expires_at`).
  - `api/app/core/limits.py`: `RateLimit` (`pk_rate_limits`, `count >= 0`), atomic PostgreSQL upsert `consume_rate_limit()` (10 attempts / 15-minute UTC fixed window), and `cleanup_expired_rate_limits()` (retention threshold `>= 900s`).
  - `api/alembic/versions/0001_identity_and_rate_limits.py` and `api/alembic/env.py`: asserts `citext` exists before creating `users`, `sessions`, and `rate_limits`; grants `SELECT, INSERT, UPDATE, DELETE` to `licentra_app` only on those 3 tables (zero grants on `alembic_version`); complete `downgrade()`.
  - `api/app/core/config.py`: `session_ttl_seconds` (`effective_session_ttl_seconds`: 24h in `demo`, 7d default in `local`/`full`, capped at `86400s` in `demo`).
  - `scripts/bootstrap_roles.sql` and `.github/workflows/ci.yml`: superuser `citext` setup in CI and Alembic upgrade/downgrade round-trip verification.
  - Tests: `api/tests/test_identity_db.py`, `api/tests/test_limits.py`.
- **Remote CI:** Committed with T04-A as `2718f19`; GitHub Actions `CI #3` reported **SUCCESS** (exact per-job test counts not quoted in current record).

### T04-C — Authentication backend (2026-12-27, commits `f9f0332`, `6d3a01f`, `32f3096`)

- **Scope completed:**
  - `api/app/modules/identity/{schemas,repository,service,dependencies,router}.py` and `api/app/main.py`: `POST /api/v1/auth/register` (`403 registration_disabled` in `demo`), `POST /api/v1/auth/login`, `POST /api/v1/auth/logout`, and `GET /api/v1/auth/me`.
  - Enforces exact `Origin` matching on writes, atomic login rate limiting committed before password verification, bounded Argon2id concurrency (`BoundedSemaphore(2)`, `5s` timeout → `503 service_busy`) outside DB transactions, session-bound CSRF double-submit verification on logout, and strict mapping of only `uq_users_email` `UniqueViolation` to `409 email_already_exists`.
  - Follow-up fixes: `6d3a01f` introduced `UserRecord` with explicit scalar column selects after `CI #4` caught SQLAlchemy Core `.scalar_one()` returning a `UUID` in `repository.py` and `test_auth_db.py`; `32f3096` updated `test_auth_db.py` to use `TestClient(app, base_url=_ORIGIN)` so `Secure` cookies are sent in HTTPS integration testing.
  - Tests: `api/tests/test_auth.py`, `api/tests/test_auth_db.py`.
- **Remote CI:** GitHub Actions `CI #6` on `32f3096` reported **SUCCESS** (exact per-job test counts not quoted in current record).

### T04-D — Minimal authentication frontend (2026-12-28, commit `1d259ce`)

- **Scope completed (8 files, zero new dependencies, plain CSS):**
  - `web/src/api/auth.ts`: same-origin typed client for `GET /api/v1/auth/me`, `POST /api/v1/auth/login`, and `POST /api/v1/auth/logout` (`credentials: "same-origin"`, `cache: "no-store"`), distinguishing HTML `502`/cold-start `503`/network errors from JSON `problem+json` `503` codes, formatting `429 Retry-After`, and reading `licentra_csrf` with in-memory fallback.
  - `web/src/features/auth/AuthPanel.tsx`: `checking`, `unauthenticated`, `authenticated`, and `unavailable` states; demo registration notice; password clearing on success/failure; synchronous `submittingRef` guard; `maxLength={254}` / `maxLength={128}`; unmount abort; manual `Check again`; and deferred one-shot `wakeSignal` retry (`pendingWakeRetryRef`) when server readiness resolves while `/me` is still pending. Zero `localStorage`/`sessionStorage` usage.
  - `web/src/components/ServerWakeNotice.tsx`, `web/src/app/App.tsx`, `web/src/index.css`: optional one-shot `onReady` callback wired to `AuthPanel` and responsive accessible plain CSS.
  - Tests: `web/src/features/auth/AuthPanel.test.tsx` (12 tests), `web/src/components/ServerWakeNotice.test.tsx` (10 tests), `web/src/app/App.test.tsx` (2 tests).
- **Verified checks (local, Node 24):** `npm run lint` (0 errors, 0 warnings), `npm run typecheck`, `npm run typecheck:functions`, `npm run typecheck:tests`, `npm test` (**4 test files, 48/48 passed** including `tests/proxy.test.ts`: 24), and `npm run build` passed. `dist/_routes.json` present; `0` secret-name hits in `dist/assets/*.js`.
- **Remote CI:** GitHub Actions `CI #7` on `1d259ce` reported **SUCCESS** (exact backend pass count not quoted in current record).

### T04 Neon Foundation — `citext` & migration `0001` (2026-12-28)

- Connected to Neon Free PG17 (`neondb`, PostgreSQL `17.12`, direct host `ep-twilight-moon-brsrj9wc.c-6.ap-southeast-1.aws.neon.tech:5432`, `sslmode=require`).
- As `neondb_owner`: executed `CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA public;` → verified `('citext', '1.6', 'public', 'neondb_owner')` (zero temporary grants needed).
- As `licentra_owner` (process-scoped `MIGRATION_DATABASE_URL`, direct endpoint, `DATABASE_URL` absent): `alembic upgrade head` succeeded (`exit 0`), recording `0001_identity_and_rate_limits` in `public.alembic_version`.
- Verified state: `alembic_version`, `users`, `sessions`, `rate_limits`, and all 8 indexes/constraints owned by `licentra_owner`; `licentra_app` has `SELECT, INSERT, UPDATE, DELETE` only on `users`, `sessions`, and `rate_limits` and **zero** privileges on `alembic_version`; `PUBLIC` has zero table grants.
- Verified unchanged `verify_runtime_role()` = `PASS` and `check_db_ready()` = `True` as `licentra_app`.

### T04 Live Verification & Closure Audit (2026-12-28)

- **Deployed target:** Commit `1d259ce` on Render Free (`https://licentra-api.onrender.com`) and Cloudflare Pages Free (`https://licentra-8w3.pages.dev`).
- **Confirmed live checks (user-supplied):**
  - `GET /api/v1/auth/me` (unauthenticated) → HTTP **`401`**, `code: unauthenticated`.
  - `POST /api/v1/auth/register` (schema-valid body from browser origin) → HTTP **`403`**, `code: registration_disabled` (confirms proxy auth, `RegisterRequest` validation, browser `Origin` match against `APP_ORIGIN`, and `demo` registration disablement).
- **Deferred (explicitly NOT live-verified yet):** No seeded account exists yet (`app.seed` / single seeded demo account belongs to **T20**). Live successful login, session persistence across reload, authenticated `GET /api/v1/auth/me` (`200`), and live logout remain deferred to **T20**.
- **Closure verdict:** **T04 COMPLETE** (with deferred live login/session/logout noted above). Next blueprint task: **T05 — Organisations, memberships, invites, permissions** (completing **M1-1**).

### T05-B — Pure RBAC permission matrix (2026-12-28, commit `8c3cc5b`)

- **Scope completed:** `api/app/modules/identity/permissions.py` (pure stdlib `enum`/`types` only: exact 5 roles, exact 7 matrix actions, `is_permitted()`, `capabilities_for()`, `admin` cannot manage `owner`, `is_demo` denies `manage_members` and `upload_agreements`, invalid inputs fail closed) and `api/tests/test_permissions.py` (150 parametrized tests covering all 35 cells and edge cases).
- **Verified locally:** Ruff check/format, mypy, `150 passed` in `test_permissions.py`, `278 passed, 21 deselected` non-PostgreSQL suite.

### T05-C — Organizations, memberships, invites schema & Neon migration `0002` (2026-12-28, commits `8c3cc5b`, `a3a12d0`)

- **Scope completed:** `api/alembic/versions/0002_orgs_memberships_invites.py` (`organizations`, `memberships`, `invites`, 5-role CHECK constraints, `ck_organizations_demo_expires_at`, `uq_memberships_org_user`, `uq_memberships_org_id`, `uq_invites_token_hash`, `uq_invites_org_id`, `sessions.active_org_id` FK `ON DELETE SET NULL`, DML-only grants to `licentra_app`, zero `alembic_version`/sequence/trigger/proc additions), updated `api/app/modules/identity/models.py`, and `api/tests/test_orgs_db.py` (6 `@pytest.mark.postgres` tests).
- **CI #9 verification:** Follow-up commit `a3a12d0` cast untyped `:t` inside `format('public.%I', CAST(:t AS text))` in `test_orgs_db.py` after `CI #8` hit `IndeterminateDatatype`. GitHub Actions **CI #9** (run ID `52253450447`, commit `a3a12d0cf13161c5879e852928fff3a641b10918`) **succeeded**.
- **Neon application (2026-12-28):** Applied `0002_orgs_memberships_invites` as `licentra_owner` on direct Neon PG17.12 (`neondb`). Verified `alembic_version = [('0002_orgs_memberships_invites',)]`, all 7 tables owned by `licentra_owner`, 20 constraints & 14 indexes present, `licentra_app` DML-only grants (zero `PUBLIC` grants, zero `alembic_version` access), zero sequences/triggers/non-extension procs, and `verify_runtime_role() = PASS` / `check_db_ready() = True`.

### T05-D — Organization services, authorization & API routes (2026-12-28, commit `b19a40b`)

- **Commit:** `b19a40b6230576c41f7bcd94718f16954d9da4b4` — `feat: complete organization and membership workflows`
- **Checkpoints 1–4 completed:**
  - **Checkpoint 1 (schemas & repository):** Added strict `extra="forbid"` request/response schemas and additive `AuthSessionResponse` fields (`active_org`, `active_role`, `capabilities`, `memberships`) preserving T04-D `isAuthSession()` compatibility; added 12 SQLAlchemy Core repository helpers with explicit column selects, `FOR UPDATE` org row locking, and atomic conditional invite consumption (`test_identity_schemas_repo.py`: 14 passed).
  - **Checkpoint 2 (service & dependencies):** Updated `register_user()` (atomic `user` + default `"{display_name}'s workspace"` org + `owner` membership + `session` with `active_org_id`), `login_user()` (earliest membership default), and `get_authenticated_session()` (fresh membership context); added `switch_active_org`, `list_members`, `add_member`, `update_member_role`, `create_invite` (7-day expiry, SHA-256 `token_hash` only), `accept_invite` (atomic one-time consumption with rollback on `403` demo / `409 already_a_member`), `ActiveOrgContext`, `get_active_org_context`, `require_org_permission`, and `require_csrf_org_permission`. Fixed audit finding by re-reading actor membership via `_lock_org_and_authorize()` inside `FOR UPDATE`-locked transactions in `add_member`, `update_member_role`, and `create_invite` (`test_orgs_service.py`: 20 passed).
  - **Checkpoint 3 (router & wiring):** Wired `POST /api/v1/auth/switch-org`, `GET /api/v1/members`, `POST /api/v1/members`, `PATCH /api/v1/members/{membership_id}`, `POST /api/v1/invites`, and `POST /api/v1/invites/accept` in `router.py` and `main.py` with CSRF/Origin checks, cross-org `404`s, and unique OpenAPI routes verified (`test_orgs_router.py`: 3 passed; `315 passed, 34 deselected` non-PostgreSQL locally).
  - **Checkpoint 4 (PostgreSQL integration tests):** Updated `test_auth_db.py` for atomic registration org/owner assertions and cleanup; added `test_orgs_service_db.py` (7 `@pytest.mark.postgres` executions) covering atomic registration rollback, `Barrier`-synchronized concurrent last-owner demotion, `Barrier`-synchronized concurrent invite acceptance, real PostgreSQL `used_at` rollback on `409`/`403`, and HTTP org switching / cross-org `404` isolation.
- **Remote CI #10 verification (user-supplied):**
  - Workflow: `CI #10` · Run ID: `52273278362` · Commit: `b19a40b6230576c41f7bcd94718f16954d9da4b4`
  - Overall result: **SUCCESS** (`1m 17s`, all CI jobs succeeded)
  - Frontend Vitest: **4 test files, 48 tests passed**
  - Informational warnings: 2 Node.js 20 deprecation warnings (non-blocking; did not fail CI).
- **Boundaries & next step:** Render remains on the previously noted T04 deployment commit (`1d259ce`) — no T05-D Render deployment is claimed here. **T06** (tenant context `after_begin` hook, `ENABLE + FORCE ROW LEVEL SECURITY`, policies, `licentra_dispatch` `SECURITY DEFINER` functions, and `M1-2` to `M1-4` isolation tests) is the **next pending task**.

### T06 — Tenant context, forced RLS, definer functions & isolation (2026-12-28 to 2026-12-29, commit `70703cf`)

- **Commit:** `70703cfb41d3c3bd060aa569f2ed6e922fd48034` — `feat: enforce tenant isolation with forced RLS`
- **Implementation completed (T06-A through T06-D):**
  - `api/app/core/tenancy.py`: explicit SQLAlchemy Core transaction-local helpers (`tenant_begin`, `tenant_connect`, `apply_transaction_context`, `normalize_context_id`) using parameterized `set_config(..., true)` with zero session-level `SET`, zero `ContextVar`, and zero engine-wide hooks (approved deviation from blueprint's `after-begin` wording).
  - `api/alembic/versions/0003_rls_and_dispatch_functions.py`: `ENABLE` + `FORCE ROW LEVEL SECURITY` on `organizations`, `memberships`, `invites`; 7 policies (`user_member_select` scoped `TO licentra_app`, 3 `tenant` + `user_self_select` on `PUBLIC`, 2 `dispatch_select` `TO licentra_dispatch`); `SECURITY DEFINER` functions `public.lookup_invite_by_token_hash(text)` (returning `org_id` only; `EXECUTE` granted to `licentra_app` by `licentra_dispatch`) and `public.list_organization_ids()` (no `EXECUTE` for `licentra_app`), fixed `search_path = pg_catalog, pg_temp`, `PUBLIC` `EXECUTE` revoked, temporary `CREATE` on `public` revoked, and Option A temporary `SET`-only membership enforced via `pg_has_role(current_user, 'licentra_dispatch', 'SET')` (and `.github/workflows/ci.yml` trap + cleanup verification).
  - `api/app/modules/identity/repository.py` & `service.py`: parameterized `lookup_invite_org_id_by_token_hash()` and tenant-context wiring across all 9 tenant-table transactions (with two-step `accept_invite` lookup → atomic tenant transaction; global tables remain global).
  - Tests: `test_tenancy.py`, `test_rls_migration_and_repo.py`, `test_identity_tenancy_wiring.py`, `test_rls_isolation_db.py`, and updated `test_auth_db.py`, `test_orgs_db.py`, `test_orgs_router.py`, `test_orgs_service.py`, `test_orgs_service_db.py`. Locally: `351 passed, 39 deselected` non-PostgreSQL tests, Ruff, format, mypy, `alembic heads`, and YAML check passed.
- **CI, deployment & production Neon evidence (T06-E / T06-F):**
  - **CI #11 (run 52281456584, commit 70703cf):** SUCCESS, reported by user. Raw logs were not independently inspected during the final closure audit.
  - **Render API:** Deployed commit `70703cf`; `/api/v1/healthz` returned HTTP `200`. *(Cloudflare Pages remains at the previously recorded `1d259ce` deployment.)*
  - **Neon migration & catalog audit:** Applied `0003_rls_and_dispatch_functions` on `neondb` using Option A temporary `SET`-only grant (subsequently revoked). Read-only catalog audit passed (`ENABLE`/`FORCE` RLS, all 7 policies, both `SECURITY DEFINER` functions with owner/volatility/`search_path`/ACLs, `licentra_dispatch` `SELECT`-only on `organizations`/`invites`, temporary membership absent, `licentra_app` attributes and zero owned objects, zero `PUBLIC` table grants).
  - **T06-F live pooled runtime verification (`licentra_app`, `-pooler`, zero persistent writes):** `verify_runtime_role=PASS`, `check_db_ready=PASS`, `lookup_invite_unknown=PASS`, `missing_context_selects=PASS`, `list_org_ids_denied=PASS`, `reset_after_commit=PASS`, `reset_after_rollback=PASS`, `reset_after_exception=PASS`, `reset_after_next_tx=PASS`, `distinct_backend_pids=1`, `same_backend_pid_observed=True`, `VERIFY_EXIT_CODE=0`, `DATABASE_URL_RESTORED_EXACT=True`.
- **Closure audit verdict & limitations:** **READY FOR CLOSURE WITH LIMITATIONS** (zero critical/important code defects). Informational evidence limitations (not T06 implementation failures): raw CI #11 logs were not independently inspected in the final closure audit; live authenticated HTTP workflows remain deferred to **T20**; cross-tenant mutations were intentionally not tested against production Neon. **M1** remains **In progress** pending **T20**. No additional T06 code changes are required before **T07**; new tenant-scoped tables in later milestones must continue following the blueprint's forced RLS requirements.

### T07 — Brands, creators, campaigns, agreement records & audit (2026-12-29, commits `1928dea`, `f595b5a`)

- **Commits:**
  - `1928dea1c47093d6c26b47c608ac71131f0adc00` — `feat: add tenant-scoped catalog agreements and audit` (33 files)
  - `f595b5acb60a9914c201403c5d8b78edaf8956f6` — `fix: include timezone database on all platforms` (`api/pyproject.toml`, `api/uv.lock`: direct cross-platform dependency `tzdata>=2026.6`)
- **Scope completed (T07-A through T07-D):**
  - **Migration `0004_catalog_agreements_audit` & ORM models (T07-A):** Created tenant-scoped `brands`, `creators`, `campaigns`, `campaign_creators`, `agreements` (metadata records only), and `audit_events` with UUID PKs, `org_id`, `created_at`, nullable `created_by` (`ON DELETE SET NULL`), `UNIQUE (org_id, id)`, composite tenant-aware foreign keys, JSONB/date/status (`draft`, `active`, `amended`, `terminated`, `expired`)/nonblank checks, keyset/FK indexes, `ENABLE` + `FORCE ROW LEVEL SECURITY`, `tenant` policies, explicit `REVOKE ALL` from `PUBLIC` and `licentra_app`, least-privilege grants (`SELECT, INSERT, UPDATE` on mutable catalog/agreement tables; `SELECT, INSERT, DELETE` on `campaign_creators`; **`SELECT, INSERT` only** on `audit_events`), and safe reverse-dependency downgrade. Registered models in `api/alembic/env.py`.
  - **Cursor pagination & append-only audit module (T07-B1):** Added `api/app/core/pagination.py` (`Cursor`, `CursorPage`, default `50` / bounds `1..100`, descending `(created_at, id)` keyset tuple filter, strict base64/JSON/UTC/UUID validation) and dedicated `api/app/modules/audit/` (`GET /api/v1/audit` guarded by `VIEW_AUDIT_LOG`, explicit `org_id` scoping, `resolve_request_id`, strict JSON-safe `to_json_safe`, connection-shared `record_event` with zero update/delete operations).
  - **Catalog module & identity wrapper (T07-B2a/b/c):** Added `identity_service.lock_org_and_authorize()` public wrapper delegating to `_lock_org_and_authorize()` (zero T05-D behavior change); implemented `brands`, `creators`, `campaigns` CRUD (`GET/POST/GET/{id}/PATCH/{id}`, no hard deletes), validated `ContactInfo`/`CreatorHandle` schemas (`extra="forbid"`, strict HTTP/HTTPS URL validation), merged campaign `PATCH` date validation via `model_fields_set`, idempotent/concurrency-safe `campaign_creators` linking/unlinking (`GET/PUT/DELETE /api/v1/campaigns/{campaign_id}/creators...`, `INSERT ... ON CONFLICT ON CONSTRAINT uq_campaign_creators_org_campaign_creator DO NOTHING RETURNING`, `201`/`200`/`409 link_conflict`), and atomic audit writes.
  - **Agreement records & catalog existence helpers (T07-C):** Added connection-scoped `ensure_brand_exists`, `ensure_creator_exists`, and `ensure_campaign_exists` in `api/app/modules/catalog/service.py`; implemented `api/app/modules/agreements/` (`GET /api/v1/agreements`, `POST /api/v1/agreements` with `EDIT_CATALOG_AND_ASSETS`, `GET /api/v1/agreements/{agreement_id}`, `AgreementStatus`, `zoneinfo.ZoneInfo` validation, nullable `campaign_id`, atomic `agreement.created` audit event; zero `PATCH`/`DELETE`/upload routes).
  - **Integration & security tests (T07-D):** Added `api/tests/test_catalog_agreements_audit_db.py` (table ownership, zero sequences, exact `licentra_app` privileges, zero `PUBLIC` grants, forced RLS/policies, missing-context & cross-tenant isolation, `pool_size=1` reset, all 6 `M2-2` composite FK rejections, `M2-3` audit immutability + bidirectional rollback, and equal-`created_at` cursor tie-breaking) and cleaned up the nested checkout in `api/tests/test_catalog_links_db.py` (concurrent linking barrier tests).
- **CI verification (user-reported; raw logs were not independently inspected):**
  - **GitHub Actions CI #12 (`1928dea`):** **SUCCESS**.
  - **Timezone portability follow-up (`f595b5a`):** Added direct `tzdata>=2026.6` dependency to `api/pyproject.toml` and `api/uv.lock` so `zoneinfo.ZoneInfo` works across Linux `python:3.12-slim` as well as Windows.
  - **GitHub Actions CI #13 (`f595b5a`):** **SUCCESS**.
  - Local verification prior to commit `1928dea`: `ruff check`, `ruff format --check` (83 files), `mypy app tests alembic` (83 source files), `pytest -q -m "not postgres"` (`455 passed, 46 deselected, 1 warning`), `git diff --check`.
- **Deployment & milestone status:** **T07 COMPLETE (implementation & CI)**. Production Neon migration `0004_catalog_agreements_audit` and T07 Render deployment are **still pending** (no production validation or deployment is claimed; Render API remains at the previously recorded `70703cf` deployment and Cloudflare Pages remains at `1d259ce`). **M2** remains **In progress** because **T08** (`M2-1`: assets, anchor dates, asset-to-agreement linking) remains.
