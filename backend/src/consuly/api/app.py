"""The web application, and how its parts are connected.

Everything except the two health endpoints needs the password (ADR 0006).
"""

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Literal

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import make_url, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from consuly.adapters.db.database import PostgresDatabase
from consuly.adapters.llm.config import load_models
from consuly.adapters.llm.gateway import PydanticAIGateway
from consuly.adapters.tools.config import ToolsFile, load_tools
from consuly.adapters.tools.modules import build_tools
from consuly.adapters.workflows.runner import Runner
from consuly.api.access import PasswordGate
from consuly.api.routes import Services, router
from consuly.application.collaboration import Collaboration
from consuly.application.controls import Controls
from consuly.application.ports import ModelGateway, Tool
from consuly.application.queries import Queries
from consuly.application.run import Run
from consuly.domain.models import DomainError, Unknown
from consuly.domain.redaction import Redactor
from consuly.settings import Settings

READY_TIMEOUT_SECONDS = 3
RETRY_SECONDS = 2

log = structlog.get_logger()


class Health(BaseModel):
    status: Literal["ok", "unavailable"]


def create_app(
    settings: Settings,
    env: Mapping[str, str] = os.environ,
    models: ModelGateway | None = None,
    tools: Sequence[Tool] | None = None,
) -> FastAPI:
    specs = load_models(settings.models_file) if settings.models_file else {}
    gateway = models or PydanticAIGateway.from_specs(specs, env)
    tools_file = load_tools(settings.tools_file) if settings.tools_file else ToolsFile()
    if tools is None:
        tools = build_tools(tools_file, env)
    keys = [env.get(spec.api_key_env, "") for spec in specs.values() if spec.api_key_env]
    keys += [env.get(name, "") for name in tools_file.secrets]
    database_password = make_url(settings.database_url).password or ""
    redactor = Redactor([settings.password, database_password, *keys])

    # Agents get their own connections. Otherwise a pause would queue behind them.
    # Hidden parameters keep record text out of error messages and logs.
    engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
    agents_engine = create_async_engine(
        settings.database_url, pool_pre_ping=True, hide_parameters=True
    )
    database = PostgresDatabase(engine, redactor)
    agents_database = PostgresDatabase(agents_engine, redactor)
    services = Services(
        collaboration=Collaboration(database, redactor),
        controls=Controls(database, redactor),
        queries=Queries(database),
        models=gateway.aliases,
        tools=tools,
    )

    async def database_ready() -> bool:
        try:
            async with asyncio.timeout(READY_TIMEOUT_SECONDS), engine.connect() as connection:
                await connection.execute(text("SELECT 1 FROM consuly.events LIMIT 1"))
        except (SQLAlchemyError, OSError, TimeoutError) as error:
            # Only the type: the message can contain connection details.
            log.warning("database_not_ready", error=type(error).__name__)
            return False
        return True

    async def open_runner() -> None:
        """Resume interrupted runs as soon as the database is there."""
        while True:
            if await database_ready():
                work = Collaboration(agents_database, redactor)
                run = Run(agents_database, work, gateway, tools)
                try:
                    runner = Runner(run, settings.database_url)
                    await runner.open()
                except Exception as error:
                    log.error("runner_not_started", error=type(error).__name__)
                    await Runner.close()
                else:
                    services.runner = runner
                    return
            await asyncio.sleep(RETRY_SECONDS)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        opening = asyncio.create_task(open_runner())
        try:
            yield
        finally:
            opening.cancel()
            await asyncio.wait([opening])
            if services.runner:
                await services.runner.close()
            await agents_engine.dispose()
            await engine.dispose()

    # The built-in docs pages load scripts from a CDN, so they stay off.
    app = FastAPI(
        title="Consuly", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None
    )
    app.state.services = services

    # Added first, so the security headers below also cover refusals.
    app.add_middleware(PasswordGate, password=settings.password)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        # Pages and data are private. Only build files with a hash in their name may be kept.
        if not request.url.path.startswith("/_app/immutable/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(DomainError)
    async def refused(_: Request, error: DomainError) -> JSONResponse:
        """Our own rules. Their messages are written for people and hold no secrets."""
        status = 404 if isinstance(error, Unknown) else 409
        return JSONResponse({"detail": str(error)}, status_code=status)

    @app.get("/healthz", operation_id="getHealth")
    async def healthz() -> Health:
        """The process is running."""
        return Health(status="ok")

    @app.get("/readyz", operation_id="getReadiness", responses={503: {"model": Health}})
    async def readyz(response: Response) -> Health:
        """The database is reachable and migrated, and objectives can run."""
        if await database_ready() and services.runner:
            return Health(status="ok")
        response.status_code = 503
        return Health(status="unavailable")

    app.include_router(router)
    if settings.static_dir:
        app.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="ui")
    return app
