# Multi-stage build: deps in builder, slim runtime image
FROM python:3.11-slim AS builder
WORKDIR /app
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential gcc \
 && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
# Install runtime deps (no dev, no embedder ML stack — embedder runs as a separate service)
RUN python -m venv /opt/feedforge \
 && /opt/feedforge/bin/pip install \
    fastapi 'uvicorn[standard]' httpx sqlalchemy 'psycopg[binary]' pgvector redis \
    pydantic pydantic-settings numpy pandas lightgbm prometheus-client \
    tenacity python-dotenv jinja2 itsdangerous slowapi

# ---- runtime stage ----
FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH=/opt/feedforge/bin:$PATH

# Non-root user
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -u 1000 ff && chown -R ff /app

COPY --from=builder /opt/feedforge /opt/feedforge
COPY --chown=ff:ff common ./common
COPY --chown=ff:ff services ./services
COPY --chown=ff:ff scripts ./scripts
COPY --chown=ff:ff infra/postgres-init.sql infra/demo-stories.jsonl ./infra/
COPY --chown=ff:ff web ./web
COPY --chown=ff:ff pyproject.toml ./

USER ff
EXPOSE 8000

# Healthcheck — fly.io / docker compose / k8s will use this
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=2).status==200 else 1)"

CMD ["python", "-m", "services.api"]
