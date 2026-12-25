"""Entry point: uvicorn --factory consuly.api.main:app"""

import structlog
from fastapi import FastAPI

from consuly.api.app import create_app
from consuly.settings import Settings


def app() -> FastAPI:
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ]
    )
    return create_app(Settings.from_env())
