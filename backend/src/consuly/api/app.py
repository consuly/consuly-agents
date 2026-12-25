"""The web application.

Everything except the two health endpoints needs the password (ADR 0006).
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Literal

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from consuly.api.access import PasswordGate
from consuly.settings import Settings

READY_TIMEOUT_SECONDS = 3

log = structlog.get_logger()


class Health(BaseModel):
    status: Literal["ok", "unavailable"]


def create_app(settings: Settings) -> FastAPI:
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await engine.dispose()

    # The built-in docs pages load scripts from a CDN, so they stay off.
    app = FastAPI(
        title="Consuly", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None
    )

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

    @app.get("/healthz", operation_id="getHealth")
    async def healthz() -> Health:
        """The process is running."""
        return Health(status="ok")

    @app.get("/readyz", operation_id="getReadiness", responses={503: {"model": Health}})
    async def readyz(response: Response) -> Health:
        """The database is reachable and migrated."""
        try:
            async with asyncio.timeout(READY_TIMEOUT_SECONDS), engine.connect() as connection:
                await connection.execute(text("SELECT 1 FROM consuly.events LIMIT 1"))
        except (SQLAlchemyError, OSError, TimeoutError) as error:
            # Only the type: the message can contain connection details.
            log.warning("database_not_ready", error=type(error).__name__)
            response.status_code = 503
            return Health(status="unavailable")
        return Health(status="ok")

    if settings.static_dir:
        app.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="ui")
    return app
