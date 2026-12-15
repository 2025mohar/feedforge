"""FastAPI app exposing /feed, /event, /healthz, /metrics, /auth/*.

Security
--------
- Session-cookie authentication (see services/api/auth.py). The user_id is
  server-issued and signed; clients cannot impersonate other users.
- Rate-limited via slowapi (in-memory; swap to Redis for multi-replica).
- Inputs validated by pydantic; SQL is parameterized end-to-end.
- The browser UI uses HttpOnly cookies, so XSS cannot exfiltrate sessions.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sqlalchemy import text

from common.config import settings
from common.db import get_session
from common.logging import get_logger, setup_logging
from common.models import Event

from .auth import clear_session, current_user
from .candidates import generate
from .middleware import (
    BodySizeLimitMiddleware,
    OriginCheckMiddleware,
    SecurityHeadersMiddleware,
    unhandled_exception_handler,
)
from .ranker import featurize, get_ranker
from .timeouts import RequestTimeoutMiddleware
from .user_vector import ensure_user, get_user_vector, update_user_vector_on_click

setup_logging()
log = get_logger(__name__)

# Key rate-limits by (user_id if signed-in, else IP) so anonymous users
# sharing a NAT get throttled together while authenticated users are
# isolated. Falls back to IP if cookie not yet set.
def _rate_key(request: Request) -> str:
    cookie = request.cookies.get(settings.session_cookie_name)
    if cookie:
        return f"sess:{cookie[:16]}"
    return f"ip:{get_remote_address(request)}"


limiter = Limiter(key_func=_rate_key)
# /docs, /redoc, /openapi.json leak the full API surface. Public in dev for
# convenience; disabled entirely in prod (returns 404) so attackers can't
# trivially enumerate endpoints and data models.
_docs_enabled = settings.env != "prod"
app = FastAPI(
    title="FeedForge",
    version="0.3.0",
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

# Middleware order: outermost (added last) wraps everything inside.
# So the body-size limiter is the *outermost* (added last) — it bails before
# any work happens on oversized requests.
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(OriginCheckMiddleware)
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(RequestTimeoutMiddleware)  # outermost: kills slow-body requests
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
    max_age=600,
)

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

# ---------- metrics ----------
FEED_REQS = Counter("feedforge_feed_requests_total", "Feed requests", ["status"])
FEED_LATENCY = Histogram("feedforge_feed_latency_seconds", "Feed latency seconds")
EVENT_REQS = Counter("feedforge_events_total", "Events recorded", ["type"])
AUTH_NEW = Counter("feedforge_auth_sessions_total", "New sessions issued")


# ---------- schemas ----------
class FeedItem(BaseModel):
    item_id: int
    title: str
    url: str | None
    author: str | None
    score: int
    descendants: int
    rank_score: float
    source: str
    age_hours: float


class FeedResponse(BaseModel):
    user_id: str
    items: list[FeedItem]
    feed_id: str | None = None
    demo_snapshot: bool = False


class EventIn(BaseModel):
    # user_id is NOT accepted from the client — derived from session cookie.
    item_id: int = Field(..., ge=1, le=2**62)
    event_type: str = Field(..., pattern=r"^(impression|click|dwell)$")
    dwell_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    rank_position: int | None = Field(default=None, ge=1, le=1000)
    feed_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class WhoAmI(BaseModel):
    user_id: str


# ---------- routes ----------
@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


def _is_trusted_metrics_client(request: Request) -> bool:
    """True if the caller is on a configured trusted network (loopback/RFC1918)."""
    import ipaddress

    if request.client is None:
        return False
    try:
        addr = ipaddress.ip_address(request.client.host)
    except ValueError:
        return False
    for net in settings.metrics_networks:
        try:
            if addr in ipaddress.ip_network(net, strict=False):
                return True
        except ValueError:
            continue
    return False


@app.get("/metrics")
def metrics(request: Request) -> PlainTextResponse:
    # Authn order:
    #   1. If METRICS_TOKEN is set, Authorization: Bearer <token> is required
    #      regardless of where the request came from.
    #   2. Otherwise allow only callers on trusted networks (loopback + RFC1918).
    #   3. Everyone else: 401.
    if settings.metrics_token:
        auth_header = request.headers.get("authorization", "")
        scheme, _, token = auth_header.partition(" ")
        # Constant-time comparison to defeat timing attacks
        import hmac

        if scheme.lower() != "bearer" or not hmac.compare_digest(token, settings.metrics_token):
            raise HTTPException(401, "metrics access denied")
    else:
        if not _is_trusted_metrics_client(request):
            raise HTTPException(401, "metrics access denied")
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/", response_class=HTMLResponse)
def root() -> HTMLResponse:
    index = WEB_DIR / "index.html"
    if index.exists():
        return HTMLResponse(index.read_text())
    return HTMLResponse("<h1>FeedForge</h1><p>API up. UI not built yet.</p>")


@app.get("/auth/whoami", response_model=WhoAmI)
def whoami(user_id: str = Depends(current_user)) -> WhoAmI:
    return WhoAmI(user_id=user_id)


@app.post("/auth/logout")
def logout(response: Response) -> dict:
    clear_session(response)
    return {"ok": True}


@app.get("/feed", response_model=FeedResponse)
@limiter.limit(settings.rate_limit_feed)
def feed(
    request: Request,
    k: int = 20,
    user_id: str = Depends(current_user),
) -> FeedResponse:
    if k <= 0 or k > 100:
        raise HTTPException(400, "k out of range")
    ensure_user(user_id)

    with FEED_LATENCY.time():
        user_vec = get_user_vector(user_id)
        cands = generate(user_vec, k=max(k * 10, 100))
        if not cands:
            FEED_REQS.labels(status="empty").inc()
            return FeedResponse(user_id=user_id, items=[])

        ids = [c.item_id for c in cands]
        with get_session() as s:
            rows = (
                s.execute(
                    text(
                        """
                        SELECT id, title, url, author, score, descendants, created_at
                        FROM items WHERE id = ANY(:ids)
                        """
                    ),
                    {"ids": ids},
                )
                .mappings()
                .all()
            )

        by_id = {r["id"]: dict(r) for r in rows}
        feature_rows = []
        for c in cands:
            r = by_id.get(c.item_id)
            if not r:
                continue
            feature_rows.append(
                {
                    "id": r["id"],
                    "title": r["title"],
                    "url": r["url"],
                    "author": r["author"],
                    "score": r["score"],
                    "descendants": r["descendants"],
                    "created_at": r["created_at"],
                    "similarity": c.similarity,
                    "source": c.source,
                }
            )

        features = featurize(feature_rows)
        scores = get_ranker().score_features(features)
        order = scores.argsort()[::-1][:k]

        now = datetime.now(timezone.utc)
        items = []
        for idx in order:
            r = feature_rows[idx]
            age_h = (now - r["created_at"]).total_seconds() / 3600.0
            items.append(
                FeedItem(
                    item_id=r["id"],
                    title=r["title"],
                    url=r["url"],
                    author=r["author"],
                    score=r["score"],
                    descendants=r["descendants"],
                    rank_score=float(scores[idx]),
                    source=r["source"],
                    age_hours=age_h,
                )
            )
        feed_id = uuid4().hex
        snapshots = [
            {
                "feed_id": feed_id,
                "user_id": user_id,
                "item_id": feature_rows[idx]["id"],
                "features": features[idx].tolist(),
            }
            for idx in order
        ]
        if snapshots:
            with get_session() as s:
                s.execute(
                    text("""
                        INSERT INTO served_candidates (feed_id, user_id, item_id, features)
                        VALUES (:feed_id, :user_id, :item_id, :features)
                    """),
                    snapshots,
                )
        FEED_REQS.labels(status="ok").inc()
        return FeedResponse(
            user_id=user_id,
            items=items,
            feed_id=feed_id,
            demo_snapshot=settings.demo_snapshot,
        )


@app.post("/event")
@limiter.limit(settings.rate_limit_event)
def post_event(
    request: Request,
    ev: EventIn,
    user_id: str = Depends(current_user),
) -> dict:
    ensure_user(user_id)
    # Confirm the referenced item exists — prevents poisoning the events
    # log with fabricated item_ids that the trainer would later see.
    with get_session() as s:
        exists = s.execute(
            text("SELECT 1 FROM items WHERE id = :i"), {"i": ev.item_id}
        ).first()
        if exists is None:
            raise HTTPException(404, "item not found")

        s.add(
            Event(
                user_id=user_id,
                item_id=ev.item_id,
                event_type=ev.event_type,
                dwell_ms=ev.dwell_ms,
                rank_position=ev.rank_position,
                feed_id=ev.feed_id,
            )
        )
    EVENT_REQS.labels(type=ev.event_type).inc()
    if ev.event_type == "click":
        update_user_vector_on_click(user_id, ev.item_id)
    return {"ok": True}


_ = settings  # silence unused-import warnings
