# FeedForge

A personalized content recommendation engine for Hacker News, built to demonstrate production-grade ML systems engineering end-to-end — ingestion, embeddings, two-stage retrieval + ranking, online learning, observability, and security.

[![CI](https://github.com/2025mohar/feedforge/actions/workflows/ci.yml/badge.svg)](https://github.com/2025mohar/feedforge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/)

---

## What it does

FeedForge ingests Hacker News stories in real time, embeds them with a sentence transformer, and serves each user a personalized feed using a two-stage **retrieval + ranking** pipeline. As users click on stories, the system updates their interest vector atomically (race-safe) and periodically retrains a LightGBM ranker on logged feedback.

**Hosted demo:** [Open FeedForge](https://feedforge-mohar.onrender.com/). It uses a snapshot of public Hacker News stories with precomputed embeddings and updates the session’s interest vector after clicks. The local quick start supports live ingestion.

![Feed screenshot](docs/screenshots/01-feed-home.png)

*Each row shows the rank score, candidate source (`ann` = retrieved by vector similarity to your interest vector, `popular` = recency/popularity fallback), latency at the bottom. p99 measured at 25 ms on dev hardware.*

## Architecture

```
       ┌─────────────┐
       │  HN API     │
       └──────┬──────┘
              │ poll
              ▼
   ┌──────────────────┐      ┌─────────────────┐
   │ Ingestion Worker │─────▶│  Postgres       │
   └──────────────────┘      │  + pgvector     │
              ▼              └────────┬────────┘
   ┌──────────────────┐               │
   │ Embedding Worker │──────────────▶│
   └──────────────────┘               │
                                      ▼
   ┌─────────┐    GET /feed    ┌──────────────────┐
   │ Browser │──────────────▶  │  FastAPI         │
   │   UI    │◀── 20 items ─── │  ├─ candidate gen│
   │         │── POST /event ─▶│  ├─ ranker (LGBM)│
   └─────────┘                 │  └─ event logger │
                               └────────┬─────────┘
                                        ▼
                               ┌──────────────────┐
                               │ Trainer (cron)   │
                               │  retrain ranker  │
                               └──────────────────┘
```

Full design rationale, latency budget, scaling story, and failure-mode write-up: **[`docs/design.md`](docs/design.md)**.

## Stack

| Layer | Tech |
|---|---|
| API | FastAPI · Pydantic v2 |
| ASGI server | uvicorn (with hardened defaults) |
| Data | Postgres 15 + pgvector |
| Cache / queues | Redis |
| Embeddings | sentence-transformers (`all-MiniLM-L6-v2`, 384-dim) |
| Ranker | LightGBM + hand-tuned heuristic fallback |
| Auth | HMAC-signed timed session cookies (`itsdangerous`) |
| Rate limit | slowapi (session-then-IP keyed) |
| Observability | Prometheus + Grafana |
| Tests | pytest, 10 tests covering auth, ranker, and a concurrent-clicks race regression |

## Quick start

```bash
# Postgres with pgvector (Docker)
docker compose -f infra/docker-compose.yml up -d

# Python deps
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Seed a few hundred HN stories
python -m scripts.backfill --limit 500

# Embed them
python -m services.embedder.worker &

# Serve
python -m services.api          # http://localhost:8000
```

Or use the Makefile shortcuts: `make up`, `make ingest`, `make embed`, `make serve`.

## What this project demonstrates

### System design
- Event-driven pipeline with stateless workers (HN ingestion, embedding, training)
- Two-stage retrieval (pgvector ANN + popularity fallback) → ranking → serving
- Train/serve consistency (the same feature builder ships in both jobs)
- Latency budget: **p99 < 100 ms** by design; measured **~25 ms p99** on dev hardware
- Observability: Prometheus counters + histograms, Grafana dashboards
- Documented scaling path (Kafka, Faiss, deep ranker, multi-region)

### ML engineering
- Sentence-transformer embeddings stored in pgvector with an `ivfflat` ANN index
- LightGBM binary-classification ranker with time-based train/val split
- **Race-safe online learning**: per-user advisory locks ensure concurrent clicks update the running-mean user vector without lost updates *(see `services/api/user_vector.py`)*
- Hand-tuned heuristic ranker handles cold start so the system is useful on day one
- Atomic model swap on deploy (no inflight-request mismatch)

### Security
A real security pass + red-team simulation was run. **40+ attack scenarios** were tested live against the running server, including:
- SQL injection, XSS via story URL, path traversal, request smuggling
- Cookie forgery, session fixation, secret-rotation replay
- Slowloris (slow body), 1MB DoS payloads, deeply-nested JSON, ANSI escape injection
- CORS bypass, CSRF from foreign origin, HTTP method tampering
- Resource exhaustion (idle connection flood, 100+ concurrent reqs)

**All 40+ attacks were defended.** Highlights of the defenses:
- HMAC-signed timed session cookies (server-side max-age enforced)
- HttpOnly + SameSite=Lax cookies, explicit Origin check on state-changing endpoints
- Conservative security headers (XFO, XCTO, COOP/CORP, Permissions-Policy)
- Pydantic input bounds + regex-validated enums on every field
- Body-size cap, app-level body-read timeout (Slowloris)
- slowapi rate limiting keyed by session-then-IP
- Per-user advisory locks (concurrent-write race condition fixed during stress testing)
- Prod-mode hardening: `/docs`, `/redoc`, `/openapi.json` disabled, `/metrics` token-gated, HSTS enabled
- A boot-time `assert_prod_safe()` refuses to start prod with a dev secret, HTTP origins, or `secure_cookie=False`

### Stress + chaos testing
- **403 req/s sustained** with no 5xx
- p50 / p95 / p99 latency: **122 / 149 / 159 ms** under 50-way parallelism
- **0 memory growth** over 200 sequential requests
- Concurrent click race regression test: 20 threads → 20 vector updates (was 2 of 20 before fix)

See [`scripts/stress.py`](scripts/stress.py) for the harness.

## Project layout

```
services/
  ingestion/   HN API poller → Postgres
  embedder/    Embeds new items, writes to pgvector
  api/         FastAPI app: /feed, /event, /metrics, /auth/*
  trainer/     Periodic LightGBM retraining job
common/        Shared models, DB session, config
web/           Minimal frontend (vanilla JS, CSP-locked)
infra/         docker-compose, Postgres schema, Prometheus
scripts/       backfill, stress test
tests/         Unit + integration tests
docs/          design.md
```

## Deploy

A ready-to-go `Dockerfile` + `fly.toml` are included.

```bash
brew install flyctl
fly launch --copy-config
fly secrets set SESSION_SECRET=...
fly deploy
```

Full step-by-step in [`docs/deploy.md`](docs/deploy.md).

## Writeup

A short [postmortem of a concurrency bug](docs/blog/race-condition-postmortem.md) I found during stress testing — discovered, diagnosed, fixed with `pg_advisory_xact_lock`, regression-tested.

## Roadmap

Sequenced by ROI for production deployment:

- [ ] Move events through Kafka/Redpanda (decouple ingestion from training)
- [ ] Replace mean-of-clicks user vector with a learned two-tower model
- [ ] Redis-backed slowapi (multi-replica rate limiting)
- [ ] Multi-region: Postgres read replicas, regional vector caches
- [ ] Google OAuth as an opt-in upgrade from anonymous sessions
- [ ] Online eval: NDCG@10, recall@50 in Grafana

## License

[MIT](LICENSE)
