"""Protection applied to every request, independent of any feature."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .logs import describe

log = logging.getLogger("tidydoc")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; "
    "font-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


class ResponseInterrupted(Exception):
    """The answer had already begun when something failed, so the connection has to be dropped."""


class SafeErrors:
    """Answers unexpected errors and logs them without their messages, which may quote private data.

    This is middleware, not an exception handler, because the web server prints in full whatever a handler sees.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self._app(scope, receive, send)
        started = False

        async def watched(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            return await self._app(scope, receive, watched)
        except Exception as error:
            log.error("unexpected error: %s", describe(error))
        if started:
            raise ResponseInterrupted
        sorry = JSONResponse({"detail": "Something went wrong on our side. Please try again."}, 500)
        return await sorry(scope, receive, send)


class SecurityHeaders:
    def __init__(self, app: ASGIApp, production: bool) -> None:
        self._app = app
        self._production = production

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self._app(scope, receive, send)

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if self._production or not scope["path"].startswith("/docs"):
                    headers["Content-Security-Policy"] = CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "same-origin"
                headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
                headers["Cross-Origin-Resource-Policy"] = "same-origin"
                if scope["path"].startswith("/api/") and "cache-control" not in headers:
                    headers["Cache-Control"] = "no-store"
                if self._production:
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        return await self._app(scope, receive, with_headers)


class CrossSiteGuard:
    """Blocks requests forged by other websites (CSRF).

    Browsers only let our own pages add a custom header, and always state the true Origin.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in SAFE_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            foreign = origin is not None and urlsplit(origin).netloc != headers.get("host")
            if foreign or headers.get("x-requested-with") != "tidydoc":
                response = JSONResponse({"detail": "This request did not come from the app."}, 403)
                return await response(scope, receive, send)
        return await self._app(scope, receive, send)


class BodyLimit:
    """Stops reading oversized requests, even when Content-Length is missing or untrue."""

    def __init__(self, app: ASGIApp, limit: int) -> None:
        self._app = app
        self._limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self._app(scope, receive, send)
        refuse = JSONResponse({"detail": f"Files can be up to {self._limit // (1024 * 1024)} MB."}, 413)
        declared = Headers(scope=scope).get("content-length", "0")
        if not declared.isdigit() or int(declared) > self._limit:
            return await refuse(scope, receive, send)
        received, exceeded = 0, False

        async def counted() -> Message:
            nonlocal received, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            received += len(message.get("body", b""))
            if received > self._limit:
                exceeded = True
                return {"type": "http.disconnect"}
            return message

        async def guarded(message: Message) -> None:
            if not exceeded:
                await send(message)

        try:
            await self._app(scope, counted, guarded)
        except Exception:
            if not exceeded:
                raise
        if exceeded:
            await refuse(scope, receive, send)
