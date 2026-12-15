"""Centralized config loaded from environment variables / .env."""
from __future__ import annotations

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    postgres_url: str = "postgresql+psycopg://feedforge:feedforge@localhost:5432/feedforge"
    @field_validator("postgres_url")
    @classmethod
    def use_psycopg(cls, value: str) -> str:
        scheme, separator, address = value.partition("://")
        if scheme in {"postgres", "postgresql"} and separator:
            return f"postgresql+psycopg://{address}"
        return value

    redis_url: str = "redis://localhost:6379/0"

    embed_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embed_dim: int = 384

    hn_api_base: str = "https://hacker-news.firebaseio.com/v0"
    ingest_poll_interval_sec: int = 30
    ingest_batch_size: int = 50

    ranker_model_path: str = "./data/ranker.lgb"
    ranker_fallback_random: bool = True

    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # Auth
    session_secret: str = "dev-secret-CHANGE-ME-in-production-this-is-not-safe"
    session_cookie_name: str = "ff_session"
    session_max_age_sec: int = 60 * 60 * 24 * 365  # 1 year
    session_secure_cookie: bool = False  # True behind HTTPS in prod

    # Rate limits
    rate_limit_feed: str = "60/minute"
    rate_limit_event: str = "120/minute"

    # CORS / CSRF
    # Comma-separated; "*" disabled deliberately. Cookies require an explicit allowlist.
    allowed_origins: str = "http://localhost:8000,http://127.0.0.1:8000,http://localhost:8765,http://127.0.0.1:8765"

    render_external_url: str = ""
    demo_snapshot: bool = False

    # DB pool
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout: int = 30

    # Hard cap on request bodies (defends embedder/DB from giant inputs)
    max_request_body_bytes: int = 64 * 1024  # 64 KB — feed payloads are tiny

    # Environment ("dev" relaxes some checks; "prod" enables strict mode)
    env: str = "dev"

    # Metrics endpoint: when set, /metrics requires `Authorization: Bearer <token>`.
    # When unset, /metrics is restricted to loopback / private IPs only.
    metrics_token: str = ""

    # Trusted networks that can hit /metrics without a token (loopback by default).
    # Comma-separated CIDRs.
    metrics_trusted_networks: str = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

    @property
    def metrics_networks(self) -> list[str]:
        return [n.strip() for n in self.metrics_trusted_networks.split(",") if n.strip()]

    # Auto-mint sessions on first contact. Set False to require an explicit
    # session create flow before /feed and /event will work.
    auto_mint_sessions: bool = True

    @property
    def origins_list(self) -> list[str]:
        if self.render_external_url:
            return [self.render_external_url.rstrip("/")]
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    def assert_prod_safe(self) -> None:
        if self.env != "prod":
            return
        problems: list[str] = []
        if "CHANGE-ME" in self.session_secret or len(self.session_secret) < 32:
            problems.append("SESSION_SECRET must be set to a strong value (>=32 chars) in prod")
        if not self.session_secure_cookie:
            problems.append("SESSION_SECURE_COOKIE must be true behind HTTPS")
        if any(o.startswith("http://") for o in self.origins_list):
            problems.append("ALLOWED_ORIGINS must be HTTPS in prod")
        if problems:
            raise RuntimeError("prod config invalid:\n  - " + "\n  - ".join(problems))


settings = Settings()
settings.assert_prod_safe()
