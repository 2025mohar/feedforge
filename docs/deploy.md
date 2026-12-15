# Deploying FeedForge to Fly.io

Step-by-step. Requires a Fly.io account (free tier works for the demo).

## 1. Install flyctl + sign in

```bash
brew install flyctl
fly auth signup     # or: fly auth login
```

## 2. Provision the app

From the project root:

```bash
fly launch --copy-config --no-deploy
```

When prompted:
- App name: `feedforge` (or whatever you like — update `fly.toml` if changed)
- Region: pick one near you
- Postgres: **yes**, attach a Fly Postgres cluster (smallest dev tier)
- Redis: **no** (we use in-memory rate limiting for the demo)
- Deploy now: **no** — we'll set secrets first

## 3. Set secrets

```bash
fly secrets set \
  SESSION_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  METRICS_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

`POSTGRES_URL` is set automatically by Fly when you attach Postgres.

## 4. Initialize pgvector + schema

Fly Postgres images don't include pgvector by default — you have to install it. Connect to your DB and run:

```bash
fly postgres connect -a <your-pg-app-name>
# in psql:
CREATE EXTENSION IF NOT EXISTS vector;
\i infra/postgres-init.sql
\q
```

(If your Fly Postgres image lacks the `vector` extension entirely, you can either rebuild from pgvector/pgvector image or use a managed Postgres elsewhere — Neon, Supabase, Railway all support pgvector out of the box.)

## 5. Deploy

```bash
fly deploy
```

Watch the build log; the healthcheck at `/healthz` should go green within ~30 seconds.

## 6. Backfill HN stories

The app will sit empty until you ingest some content. SSH into the container and run the backfill:

```bash
fly ssh console -C 'python -m scripts.backfill --limit 500'
fly ssh console -C 'python -m services.embedder.worker' &   # let it run for a minute
```

Or run them once locally pointing at the Fly Postgres URL.

## 7. Open the demo

```bash
fly open
```

The URL will be `https://feedforge.fly.dev` (or your custom app name). Update `ALLOWED_ORIGINS` in `fly.toml` if you change it.

## Cost

The demo runs on Fly's free allowance:
- 1 shared-cpu-1x VM (256 MB free, we use 512 MB)
- 1 Postgres dev cluster (1 GB free)
- ~0.5 GB outbound bandwidth/month

Total: **$0/month** for a portfolio demo with light traffic. Spinning down automatically when idle (`auto_stop_machines = "stop"`).

## Alternatives

Same architecture works on:
- **Railway**: connect repo, set env vars, attach Postgres with pgvector add-on
- **Render**: deploy from GitHub, attach managed Postgres
- **Self-hosted**: `docker compose -f infra/docker-compose.yml up -d` then point a reverse proxy at the API

## Applying the ranking schema and activating a model

Run `infra/postgres-init.sql` against the target database before deploying the
updated API. The script can be reapplied to an existing database. Older events
remain available for analysis. Training uses candidate snapshots captured after
the upgrade and waits one day for click labels to mature.

Run `python -m services.trainer.train` with the same `RANKER_MODEL_PATH` as the API
and a shared filesystem or mounted volume. After the trainer reports it saved a
model, restart all API workers so they load the new version. Keep the previous
model artifact if you need to roll back.
