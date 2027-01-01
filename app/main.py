"""Composition root: the only place that knows how the parts fit together."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from .accounts.router import router as accounts_router
from .core.config import Settings, get_settings
from .core.database import Database
from .core.errors import AppError
from .core.middleware import BodyLimit, CrossSiteGuard, SecurityHeaders
from .core.rate_limit import RateLimiter
from .documents.router import router as documents_router
from .documents.service import DocumentService
from .documents.storage import FileStorage
from .engine.pipeline import DocumentFormatter
from .engine.renderer import Renderer
from .spec.assisted import AssistedInterpreter
from .spec.interpreter import Interpreter, RuleInterpreter

STATIC = Path(__file__).parent / "web" / "static"
CLEANUP_SECONDS = 600
log = logging.getLogger("tidydoc")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    rules = RuleInterpreter()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.documents.resume()
        cleaner = asyncio.create_task(_keep_clean(app.state.documents))
        yield
        cleaner.cancel()
        await asyncio.to_thread(app.state.documents.close)

    hidden = {"docs_url": None, "redoc_url": None, "openapi_url": None} if settings.production else {}
    app = FastAPI(title="TidyDoc", version="0.1.0", lifespan=lifespan, **hidden)
    database = Database(settings.database_url)
    app.state.settings = settings
    app.state.database = database
    app.state.limiter = RateLimiter()
    app.state.rules = rules
    app.state.documents = DocumentService(
        settings, database, FileStorage(settings.storage_dir), DocumentFormatter(Renderer(settings.render_timeout)),
        _interpreter(settings, rules),
    )  # fmt: skip

    app.add_middleware(CrossSiteGuard)
    app.add_middleware(BodyLimit, limit=settings.max_upload_bytes + 64 * 1024)
    app.add_middleware(SecurityHeaders, production=settings.production)
    _handle_errors(app)
    app.include_router(accounts_router)
    app.include_router(documents_router)

    @app.get("/healthz", include_in_schema=False)
    def health() -> dict:
        with database.session() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _interpreter(settings: Settings, rules: RuleInterpreter) -> Interpreter:
    key = settings.ai_api_key.get_secret_value()
    if not (settings.ai_base_url and settings.ai_model and key):
        return rules
    client = httpx.Client(base_url=settings.ai_base_url.rstrip("/") + "/", timeout=20,
                          headers={"Authorization": f"Bearer {key}"})  # fmt: skip
    return AssistedInterpreter(rules, client, settings.ai_model)


async def _keep_clean(documents: DocumentService) -> None:
    while True:
        try:
            await asyncio.to_thread(documents.purge_expired)
        except Exception:
            log.exception("clean-up failed; will try again")
        await asyncio.sleep(CLEANUP_SECONDS)


def _handle_errors(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def expected(_: Request, error: AppError) -> JSONResponse:
        return JSONResponse({"detail": error.message}, error.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # The submitted values are left out: they may contain a password.
        fields = {str(e["loc"][-1]): e["type"] for e in error.errors()}
        return JSONResponse({"detail": _explain(fields), "fields": list(fields)}, 422)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, error: Exception) -> JSONResponse:
        log.error("unhandled error", exc_info=error)
        return JSONResponse({"detail": "Something went wrong on our side. Please try again."}, 500)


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
