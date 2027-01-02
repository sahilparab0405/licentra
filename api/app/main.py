import hmac
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from app.core.config import Settings, load_settings
from app.core.db import check_db_ready, create_db_engine, verify_runtime_role
from app.core.errors import register_error_handlers
from app.jobs.router import router as jobs_router
from app.jobs.worker import EmbeddedJobWorker, JobHandler, TerminalFailureHandler
from app.modules.agreements.processor import (
    PROCESS_DOCUMENT_JOB_TYPE,
    build_process_document_handler,
    build_process_document_terminal_failure_handler,
)
from app.modules.agreements.router import documents_router
from app.modules.agreements.router import router as agreements_router
from app.modules.audit.router import router as audit_router
from app.modules.catalog.router import (
    assets_router,
    brands_router,
    campaigns_router,
    creators_router,
)
from app.modules.identity.router import invites_router, members_router
from app.modules.identity.router import router as auth_router
from app.modules.rights.router import (
    draft_terms_router,
    relations_router,
)
from app.modules.rights.router import (
    inventory_router as rights_inventory_router,
)
from app.modules.rights.router import (
    router as rights_agreements_router,
)
from app.storage.base import StorageAdapter
from app.storage.factory import build_storage_adapter

StartupCheck = Callable[[Engine], None]
_PUBLIC_HEALTH_PATH = "/api/v1/healthz"


def _extract_proxy_secret(settings: Settings | None) -> str | None:
    if settings is None or settings.proxy_shared_secret is None:
        return None
    secret = settings.proxy_shared_secret.get_secret_value().strip()
    return secret or None


def create_app(
    settings: Settings | None = None,
    *,
    engine: Engine | None = None,
    storage_adapter: StorageAdapter | None = None,
    job_handlers: Mapping[str, JobHandler] | None = None,
    job_worker: EmbeddedJobWorker | None = None,
    startup_check: StartupCheck = verify_runtime_role,
) -> FastAPI:
    """Create the Licentra FastAPI app with mandatory runtime DB role verification."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        owns_engine = engine is None
        runtime_engine = engine
        worker_started = False
        if settings is not None:
            application.state.settings = settings
            application.state.proxy_shared_secret = _extract_proxy_secret(settings)
        if runtime_engine is None:
            runtime_settings = settings if settings is not None else load_settings()
            application.state.settings = runtime_settings
            application.state.proxy_shared_secret = _extract_proxy_secret(runtime_settings)
            runtime_engine = create_db_engine(
                runtime_settings.database_url.get_secret_value().strip(),
                disable_prepared_statements=runtime_settings.db_disable_prepared_statements,
            )
        active_settings = getattr(application.state, "settings", None)
        if getattr(application.state, "storage_adapter", None) is None:
            if active_settings is not None:
                application.state.storage_adapter = build_storage_adapter(active_settings)
        if getattr(application.state, "job_worker", None) is None:
            if owns_engine and active_settings is not None:
                active_storage: StorageAdapter | None = getattr(
                    application.state, "storage_adapter", None
                )
                resolved_handlers: Mapping[str, JobHandler]
                resolved_failure_hooks: Mapping[str, TerminalFailureHandler] | None = None
                if job_handlers is not None:
                    resolved_handlers = job_handlers
                elif active_storage is not None:
                    resolved_handlers = {
                        PROCESS_DOCUMENT_JOB_TYPE: build_process_document_handler(
                            active_storage,
                            max_pages=active_settings.max_pages,
                        )
                    }
                    resolved_failure_hooks = {
                        PROCESS_DOCUMENT_JOB_TYPE: (
                            build_process_document_terminal_failure_handler()
                        )
                    }
                else:
                    resolved_handlers = {}
                application.state.job_worker = EmbeddedJobWorker(
                    runtime_engine,
                    resolved_handlers,
                    on_terminal_failure=resolved_failure_hooks,
                    worker_mode=active_settings.effective_worker_mode,
                )
        try:
            startup_check(runtime_engine)
            application.state.engine = runtime_engine
            active_worker: EmbeddedJobWorker | None = getattr(application.state, "job_worker", None)
            if active_worker is not None:
                active_worker.start()
                worker_started = True
            yield
        finally:
            active_worker = getattr(application.state, "job_worker", None)
            if worker_started and active_worker is not None:
                active_worker.stop()
            application.state.engine = None
            if job_worker is None:
                application.state.job_worker = None
            if storage_adapter is None:
                application.state.storage_adapter = None
            if settings is None:
                application.state.settings = None
                application.state.proxy_shared_secret = None
            if owns_engine:
                runtime_engine.dispose()

    application = FastAPI(title="Licentra API", lifespan=lifespan)
    application.state.settings = settings
    application.state.proxy_shared_secret = _extract_proxy_secret(settings)
    application.state.storage_adapter = storage_adapter
    application.state.job_worker = job_worker
    register_error_handlers(application)
    application.include_router(auth_router)
    application.include_router(members_router)
    application.include_router(invites_router)
    application.include_router(audit_router)
    application.include_router(brands_router)
    application.include_router(creators_router)
    application.include_router(campaigns_router)
    application.include_router(assets_router)
    application.include_router(agreements_router)
    application.include_router(documents_router)
    application.include_router(jobs_router)
    application.include_router(rights_agreements_router)
    application.include_router(draft_terms_router)
    application.include_router(relations_router)
    application.include_router(rights_inventory_router)

    @application.middleware("http")
    async def proxy_auth_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        # Never trust client-supplied forwarded IP headers before secret verification.
        request.state.client_ip = None

        if request.method == "GET" and request.url.path == _PUBLIC_HEALTH_PATH:
            return await call_next(request)

        expected_secret: str | None = getattr(application.state, "proxy_shared_secret", None)
        if expected_secret is not None:
            provided_secret = request.headers.get("x-proxy-secret")
            if provided_secret is None or not hmac.compare_digest(
                provided_secret.encode("utf-8"),
                expected_secret.encode("utf-8"),
            ):
                return JSONResponse(status_code=403, content={"error": "forbidden"})

            raw_client_ip = request.headers.get("x-client-ip", "").strip()
            request.state.client_ip = raw_client_ip or None

        return await call_next(request)

    @application.get(_PUBLIC_HEALTH_PATH)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/api/v1/readyz")
    def readyz() -> JSONResponse:
        active_engine: Engine | None = getattr(application.state, "engine", None)
        if active_engine is None or not check_db_ready(active_engine):
            return JSONResponse(status_code=503, content={"status": "unavailable"})
        return JSONResponse(status_code=200, content={"status": "ready"})

    return application


app = create_app()
