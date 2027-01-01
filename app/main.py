"""The web server: routes, protection and housekeeping around the parts built by assembly.py."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import text

from .accounts.router import router as accounts_router
from .assembly import assemble
from .core.audit import forget_old
from .core.config import Settings, get_settings
from .core.errors import AppError
from .core.logs import describe
from .core.middleware import BodyLimit, CrossSiteGuard, SafeErrors, SecurityHeaders
from .core.rate_limit import RequestLimits
from .core.workspace import remove_abandoned_workspaces
from .data.router import router as cleanings_router
from .documents.router import router as documents_router
from .jobs.runner import JobRunner
from .letters.router import router as letters_router

STATIC = Path(__file__).parent / "web" / "static"
RECOVER_SECONDS = 15
CLEANUP_SECONDS = 600
log = logging.getLogger("tidydoc")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    services = assemble(settings)
    jobs = services.jobs

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        jobs.resume()
        cleaner = asyncio.create_task(_keep_clean(jobs, settings.keep_audit_days))
        yield
        cleaner.cancel()
        await asyncio.to_thread(jobs.close)

    hidden = {"docs_url": None, "redoc_url": None, "openapi_url": None} if settings.production else {}
    app = FastAPI(title="TidyDoc", version="0.1.0", lifespan=lifespan, **hidden)
    app.state.settings = settings
    app.state.database = services.database
    app.state.limiter = services.limiter
    app.state.limits = RequestLimits(services.limiter, settings)
    app.state.rules = services.rules
    app.state.jobs = services.jobs
    app.state.documents = services.documents
    app.state.cleanings = services.cleanings
    app.state.letters = services.letters

    app.add_middleware(CrossSiteGuard)
    app.add_middleware(BodyLimit, limit=settings.max_upload_bytes + 64 * 1024)
    app.add_middleware(SafeErrors)
    app.add_middleware(SecurityHeaders, production=settings.production)
    _handle_errors(app)
    app.include_router(accounts_router)
    app.include_router(documents_router)
    app.include_router(cleanings_router)
    app.include_router(letters_router)

    @app.get("/healthz", include_in_schema=False)
    def health() -> dict:
        with services.database.session() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ok" if _redis_answers(services.redis) else "degraded"}

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _redis_answers(redis: Redis | None) -> bool:
    try:
        return redis is None or bool(redis.ping())
    except RedisError:
        return False


async def _keep_clean(jobs: JobRunner, audit_days: int) -> None:
    """Looks for forgotten jobs often, and for expired files every ten minutes."""
    for turn in itertools.count():
        try:
            await asyncio.to_thread(jobs.recover)
            if turn % (CLEANUP_SECONDS // RECOVER_SECONDS) == 0:
                await asyncio.to_thread(jobs.purge_expired)
                await asyncio.to_thread(remove_abandoned_workspaces)
                await asyncio.to_thread(_forget_old_events, jobs, audit_days)
        except Exception as error:
            log.error("clean-up failed; will try again: %s", describe(error))
        await asyncio.sleep(RECOVER_SECONDS)


def _forget_old_events(jobs: JobRunner, days: int) -> None:
    with jobs.database.session() as db:
        forget_old(db, days)


def _handle_errors(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def expected(_: Request, error: AppError) -> JSONResponse:
        return JSONResponse({"detail": error.message}, error.status, error.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # The submitted values are left out: they may contain a password.
        fields = {str(e["loc"][-1]): e["type"] for e in error.errors()}
        return JSONResponse({"detail": _explain(fields), "fields": list(fields)}, 422)


def _explain(fields: dict[str, str]) -> str:
    if "email" in fields:
        return "Please enter a valid email address."
    if {"password", "new"} & fields.keys():
        return "Passwords need at least 10 characters."
    if "name" in fields:
        return "Please enter a name."
    if "instructions" in fields:
        return "Please describe the format you want (up to 2,000 characters)."
    return "Some of the information sent was not valid."
