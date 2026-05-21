"""HTTP middleware: body-size cap, security headers, origin check, global error handler.

Layering note: middleware runs in registration order on the request path and
reverse order on the response path. We register them so that:
  1. body-size limit fires before any parsing
  2. origin check fires before the route handler can do work
  3. security headers are always added on the way out
  4. uncaught exceptions never leak stack traces
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

from common.config import settings

log = logging.getLogger(__name__)

STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Endpoints that intentionally accept cross-origin GET (none right now,
# but listed here for clarity). Add e.g. "/metrics" if you scrape from
# another origin.
PUBLIC_PATHS: set[str] = set()


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject requests whose Content-Length exceeds the configured cap.

    Doesn't read the body — relies on the declared header. Combined with
    a reverse proxy that also enforces a max, this is robust enough.
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method in STATE_CHANGING_METHODS:
            cl = request.headers.get("content-length")
            if cl is not None:
                try:
                    if int(cl) > settings.max_request_body_bytes:
                        return JSONResponse(
                            {"detail": "request body too large"}, status_code=413
                        )
                except ValueError:
                    return JSONResponse({"detail": "bad content-length"}, status_code=400)
        return await call_next(request)


class OriginCheckMiddleware(BaseHTTPMiddleware):
    """Block cross-origin state-changing requests (CSRF defense-in-depth).

    SameSite=Lax already blocks most CSRF for cookies, but this middleware
    adds an explicit Origin/Referer check on POST/PUT/PATCH/DELETE so
    forgery from a non-allowlisted origin is rejected.
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method in STATE_CHANGING_METHODS and request.url.path not in PUBLIC_PATHS:
            origin = request.headers.get("origin")
            referer = request.headers.get("referer")
            allowed = settings.origins_list

            check = origin or referer
            if check is None:
                # Non-browser client (curl, server-to-server). Allow only if
                # request comes via loopback in dev. In prod, require Origin.
                client_host = request.client.host if request.client else ""
                if settings.env == "prod" or client_host not in {"127.0.0.1", "::1", "localhost"}:
                    return JSONResponse({"detail": "missing Origin header"}, status_code=403)
            else:
                if not any(check.startswith(a) for a in allowed):
                    return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach a conservative set of security headers to every response."""

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        # Cross-origin isolation defaults; relax if you embed third-party iframes
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        if settings.env == "prod":
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        # `Server` is stripped at the uvicorn level (see services/api/__main__.py).
        # We also drop any `X-Powered-By` that downstream code or a misconfigured
        # proxy might accidentally inject.
        for key in ("x-powered-by", "X-Powered-By"):
            if key in h:
                del h[key]
        return response


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Final safety net: never leak stack traces to clients."""
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "internal server error"}, status_code=500)
