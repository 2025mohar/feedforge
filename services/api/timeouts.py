"""Per-request body-read timeout middleware.

Why it exists
-------------
uvicorn does not enforce a deadline on incoming request bodies, which makes
the server vulnerable to Slowloris-style attacks: a client opens a connection,
declares `Content-Length: 10000`, and then sends one byte every few seconds.
The connection stays open consuming a worker slot indefinitely.

This middleware races the downstream handler against a wall-clock timeout.
If the handler doesn't return (typically because it's still waiting for body
bytes) inside `BODY_READ_TIMEOUT_SEC`, we cancel and return 408 Request Timeout.

In production behind a reverse proxy (nginx, caddy, cloudflare), the proxy's
`client_body_timeout` makes this redundant — but it's a useful safety net
when uvicorn is the public-facing server.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

BODY_READ_TIMEOUT_SEC = 8.0


class RequestTimeoutMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            return await asyncio.wait_for(call_next(request), timeout=BODY_READ_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            return JSONResponse({"detail": "request timeout"}, status_code=408)
