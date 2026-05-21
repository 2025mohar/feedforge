"""Entrypoint that launches uvicorn with security-hardened defaults.

Why this exists: the `Server: uvicorn` response header is written at the
ASGI server level, *after* application middleware runs. Stripping it
requires passing `server_header=False` to uvicorn itself. Centralizing
the launch here means `python -m services.api` is the one supported way
to run the API and the flag can't be forgotten.
"""
from __future__ import annotations

import uvicorn

from common.config import settings


def main() -> None:
    uvicorn.run(
        "services.api.app:app",
        host=settings.api_host,
        port=settings.api_port,
        server_header=False,        # removes "Server: uvicorn"
        date_header=True,           # keep Date (useful for caches/proxies)
        proxy_headers=True,         # trust X-Forwarded-* only behind a known proxy
        forwarded_allow_ips="127.0.0.1",
        access_log=False,           # structured logs only; uvicorn access spam is noisy
        # DoS defenses ----------------------------------------------------------
        timeout_keep_alive=5,       # close idle keep-alives after 5s (slowloris)
        limit_concurrency=512,      # cap simultaneous in-flight requests
        limit_max_requests=10_000,  # respawn worker every 10k requests (memory drift)
        h11_max_incomplete_event_size=16 * 1024,  # max header bytes (default 16KB ok)
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
