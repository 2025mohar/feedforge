"""Unit tests for the session-cookie auth helpers."""
from __future__ import annotations

from services.api.auth import mint_user_id, sign, verify


def test_mint_format():
    uid = mint_user_id()
    assert uid.startswith("u_")
    assert 10 < len(uid) < 64
    assert all(c.isalnum() or c in "_-" for c in uid)


def test_sign_then_verify_roundtrip():
    uid = mint_user_id()
    token = sign(uid)
    assert token != uid
    assert verify(token) == uid


def test_tampered_token_rejected():
    uid = mint_user_id()
    token = sign(uid)
    # flip one character of the signature; verify must reject it
    tampered = token[:-2] + ("a" if token[-2] != "a" else "b") + token[-1]
    assert verify(tampered) is None


def test_garbage_token_rejected():
    assert verify("not-a-token") is None
    assert verify("") is None


def test_signed_payload_must_look_like_user_id():
    # If someone manages to sign with the same secret but a junk payload,
    # verify must still reject anything not matching the user_id shape.
    from itsdangerous import URLSafeTimedSerializer

    from common.config import settings
    s = URLSafeTimedSerializer(settings.session_secret, salt="ff-session-v1")
    junk = s.dumps("admin")  # no u_ prefix
    assert verify(junk) is None


def test_oversize_cookie_rejected():
    # Defense against header-padding DoS — verify bails before HMAC math.
    huge = "A" * 10_000
    assert verify(huge) is None


def test_expired_session_rejected(monkeypatch):
    """A cookie signed long ago must be rejected even with a valid signature."""
    import time as _time

    from itsdangerous import URLSafeTimedSerializer

    from common.config import settings

    s = URLSafeTimedSerializer(settings.session_secret, salt="ff-session-v1")
    uid = mint_user_id()
    token = s.dumps(uid)
    # Force the serializer's notion of "now" to be far in the future,
    # making any existing token effectively expired against max_age.
    real_time = _time.time
    monkeypatch.setattr(
        "itsdangerous.timed.time.time",
        lambda: real_time() + settings.session_max_age_sec + 3600,
    )
    assert verify(token) is None
