# FeedForge — Design Notes

## Goals

1. Serve a personalized Hacker News feed with **p99 latency < 100ms**.
2. Improve quality over time from real user feedback (online learning loop).
3. Be a credible demonstration of production ML systems for a portfolio.

## Non-goals (for v1)

- Multi-region replication
- Strict exactly-once event delivery
- Sub-second freshness for newly published items (≤1 min is fine)

## Components

### Ingestion
- Polls Hacker News firebase API every 30s.
- Upserts items into Postgres (`items` table).
- Stateless aside from Postgres — can be scaled with a leader-elected lock,
  but a single replica is fine for HN's volume.

### Embedder
- Cron-style worker scanning `items WHERE embedded_at IS NULL`.
- Uses `sentence-transformers/all-MiniLM-L6-v2` (384-dim, ~80MB, CPU-friendly).
- Writes to `item_embeddings` (pgvector) + stamps `items.embedded_at`.
- Idempotent and crash-safe by design — restart picks up where it left off.

### Candidate generation
- Two strategies merged:
  1. **ANN vector search** against the user's interest embedding (pgvector
     `ivfflat`, cosine distance). Restricted to last 7 days to keep the
     candidate set fresh.
  2. **Popularity/recency fallback** for cold-start users and freshness mix.
- Returns up to 200 candidates per request.

### Ranker
- LightGBM binary classifier (P(click | features)) when trained.
- Features: cosine similarity to user vector, log(HN score), log(comments),
  age in hours, ANN-vs-popular flag.
- Falls back to a hand-tuned heuristic at cold-start so the system is
  useful on day one.
- Train/serve consistency: `featurize()` lives in the API module, the
  trainer imports the same logic shape.

### Click logger + online learning
- `POST /event` records `impression` / `click` / `dwell` rows.
- On every click, the user's interest embedding is updated as the
  running mean of clicked item embeddings (L2-normalized).
- Periodic trainer job rebuilds the LightGBM model from accumulated
  events and atomically swaps the file the API reads at startup.
  (Hot-reload via SIGHUP is a v2 enhancement.)

## Data model

```
items                   (id PK, title, url, score, ..., embedded_at)
item_embeddings         (item_id PK, vector(384), ivfflat ANN index)
users                   (id PK)
user_embeddings         (user_id PK, vector(384), n_events)
events                  (id, user_id, item_id, event_type, rank_position, ...)
```

## Latency budget (target p99 < 100ms)

| Stage | Budget |
|---|---|
| Auth + parse | 2 ms |
| Fetch user vector | 3 ms |
| ANN candidate gen (k=200) | 25 ms |
| Hydrate metadata | 10 ms |
| Feature build + LGBM scoring | 5 ms |
| Serialize | 5 ms |
| **Total** | **~50 ms** |

Headroom for GC and network. If candidate gen becomes the bottleneck:
move to a dedicated vector DB (Qdrant/Milvus) with HNSW.

## Scaling story (talk track for interviews)

1. **Reads dominate.** Feed reads scale horizontally — API is stateless,
   put it behind a load balancer. Cache hot user feeds in Redis with
   short TTL (15–30s).
2. **Writes are bursty.** Events should go through Kafka/Redpanda so the
   API doesn't block on Postgres. A consumer batches inserts.
3. **Embedding is CPU-bound.** Move the embedder to a GPU node when item
   volume grows, or use a remote embedding API (OpenAI / Cohere) for
   simplicity.
4. **Vector search is the long pole.** pgvector with `ivfflat` is good
   for ≤10M items; beyond that move to Qdrant/Milvus with HNSW for
   logarithmic recall vs. recall tradeoff control.
5. **Model serving.** When the ranker gets bigger, split it into its own
   service (gRPC), allowing independent scaling and canary deploys.

## Failure modes

- **HN API down**: ingestion retries with backoff; embedder keeps working
  on backlog; API serves slightly stale items.
- **Postgres down**: API returns 503 (fail-closed for now). Future:
  fall back to Redis cache for read traffic.
- **Embedder lagging**: items appear in feed only after embedding
  completes (we filter `embedded_at IS NOT NULL` in popularity path too).
- **Ranker model corrupt**: API falls back to heuristic; alerts fire.

## Alternatives considered

- **Pure vector search (no ranker).** Rejected: lacks recency/popularity
  signal, can't blend business rules.
- **End-to-end neural ranker.** Rejected for v1: harder to debug, more
  infra. LightGBM gives strong baseline with interpretable features.
- **Pinecone/managed vector DB.** Rejected for v1: pgvector keeps the
  stack to two infra components (Postgres + Redis). Documented as a
  migration path.

## What this project demonstrates

- **Systems**: event-driven pipeline, idempotent workers, ANN at the
  storage layer, train/serve consistency, observability with
  Prometheus/Grafana, latency budgeting.
- **ML**: embeddings, two-stage retrieval+ranking, online interest
  vectors, offline-evaluable ranker (NDCG/recall@k), cold-start
  handling, feedback loop.
