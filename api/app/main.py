from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from app.core.config import Settings, load_settings
from app.core.db import check_db_ready, create_db_engine, verify_runtime_role

StartupCheck = Callable[[Engine], None]


def create_app(
    settings: Settings | None = None,
    *,
    engine: Engine | None = None,
    startup_check: StartupCheck = verify_runtime_role,
) -> FastAPI:
    """Create the Licentra FastAPI app with mandatory runtime DB role verification."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        owns_engine = engine is None
        runtime_engine = engine
        if runtime_engine is None:
            runtime_settings = settings if settings is not None else load_settings()
            runtime_engine = create_db_engine(
                runtime_settings.database_url.get_secret_value().strip(),
                disable_prepared_statements=runtime_settings.db_disable_prepared_statements,
            )
        try:
            startup_check(runtime_engine)
            application.state.engine = runtime_engine
            yield
        finally:
            application.state.engine = None
            if owns_engine:
                runtime_engine.dispose()

    application = FastAPI(title="Licentra API", lifespan=lifespan)

    @application.get("/api/v1/healthz")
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
