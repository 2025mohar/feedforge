"""Session-cookie authentication.

Strategy
--------
- The server is the *only* source of truth for user identity.
- On first contact the server mints a random `user_id` and stores it inside
  an HMAC-signed cookie (`itsdangerous.URLSafeSerializer`).
- The cookie is `HttpOnly` (JS can't read it → XSS resilient) and
  `SameSite=Lax` (mitigates basic CSRF for state-changing requests).
- Clients can never set or forge `user_id`; tampering invalidates the
  signature and we issue a fresh anonymous session.

This is intentionally lightweight: no passwords, no DB lookup per request.
A future upgrade path could add Google OAuth as a way to *upgrade* an
anonymous session into a named one, preserving the user_id linkage.
"""
from __future__ import annotations

import secrets

from fastapi import Cookie, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from common.config import settings

# Max cookie size we'll bother trying to verify. A legitimate signed token
# is well under 100 bytes; anything larger is either tampered or a DoS probe.
_MAX_COOKIE_BYTES = 256


def _serializer() -> URLSafeTimedSerializer:
    # Timed serializer embeds an HMAC'd timestamp in the token so we can
    # enforce a server-side max-age on the cookie (defense vs. stolen-cookie
    # replay). Rotating settings.session_secret invalidates all existing
    # sessions; for a non-disruptive rotation, use the fallback_secrets kwarg.
    return URLSafeTimedSerializer(settings.session_secret, salt="ff-session-v1")


def mint_user_id() -> str:
    # 16 bytes ≈ 22 chars of url-safe random data — collision-resistant
    return "u_" + secrets.token_urlsafe(12)


def sign(user_id: str) -> str:
    return _serializer().dumps(user_id)


def verify(cookie_value: str) -> str | None:
    """Verify a signed session cookie. Returns the user_id or None.

    Rejects on: oversize input, missing/wrong signature, expired age,
    or payload that doesn't match the user_id shape (defense-in-depth
    in case someone manages to sign a non-user_id string with our secret).
    """
    if not cookie_value or len(cookie_value) > _MAX_COOKIE_BYTES:
        return None
    try:
        uid = _serializer().loads(cookie_value, max_age=settings.session_max_age_sec)
    except SignatureExpired:
        return None
    except BadSignature:
        return None
    if not isinstance(uid, str) or not uid.startswith("u_") or len(uid) > 64:
        return None
    return uid


def _set_cookie(response: Response, user_id: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=sign(user_id),
        max_age=settings.session_max_age_sec,
        httponly=True,
        secure=settings.session_secure_cookie,
        samesite="lax",
        path="/",
    )


def current_user(
    response: Response,
    ff_session: str | None = Cookie(default=None, alias="ff_session"),
) -> str:
    """FastAPI dependency: returns the user's id, issuing a new session if needed.

    Behavior controlled by `settings.auto_mint_sessions`:
      - True  (default): anonymous callers get a fresh signed cookie on first hit.
                         Standard for feed-style apps (no signup friction).
      - False: anonymous callers get HTTP 401 — they must call an explicit
               session-creation endpoint first.

    Side effect: writes `Set-Cookie` only when a new session is minted.
    """
    if ff_session:
        uid = verify(ff_session)
        if uid:
            return uid
    if not settings.auto_mint_sessions:
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail="no session")
    uid = mint_user_id()
    _set_cookie(response, uid)
    return uid


def require_session(
    ff_session: str | None = Cookie(default=None, alias="ff_session"),
) -> str:
    """Strict variant: never auto-mints. Use for endpoints that must reject
    anonymous traffic regardless of `auto_mint_sessions`. Returns 401 if
    the cookie is missing or tampered."""
    from fastapi import HTTPException
    if not ff_session:
        raise HTTPException(status_code=401, detail="authentication required")
    uid = verify(ff_session)
    if not uid:
        raise HTTPException(status_code=401, detail="invalid session")
    return uid


def clear_session(response: Response) -> None:
    response.delete_cookie(settings.session_cookie_name, path="/")
