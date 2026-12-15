CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS items (
    id BIGINT PRIMARY KEY,
    type TEXT NOT NULL,
    title TEXT,
    url TEXT,
    text TEXT,
    author TEXT,
    score INT DEFAULT 0,
    descendants INT DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    embedded_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS items_created_at_idx ON items (created_at DESC);
CREATE INDEX IF NOT EXISTS items_embedded_idx ON items (embedded_at) WHERE embedded_at IS NULL;

CREATE TABLE IF NOT EXISTS item_embeddings (
    item_id BIGINT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    embedding vector(384) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS item_embeddings_ann_idx
    ON item_embeddings USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_embeddings (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    embedding vector(384) NOT NULL,
    n_events INT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS events (
    id BIGSERIAL PRIMARY KEY,
    user_id TEXT NOT NULL,
    item_id BIGINT NOT NULL,
    event_type TEXT NOT NULL, -- impression | click | dwell
    dwell_ms INT,
    rank_position INT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS events_user_idx ON events (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS events_item_idx ON events (item_id);

ALTER TABLE events ADD COLUMN IF NOT EXISTS feed_id TEXT;
CREATE INDEX IF NOT EXISTS events_feed_click_idx
    ON events (feed_id, user_id, item_id) WHERE event_type = 'click';

CREATE TABLE IF NOT EXISTS served_candidates (
    feed_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    item_id BIGINT NOT NULL,
    features REAL[] NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (feed_id, item_id)
);
CREATE INDEX IF NOT EXISTS served_candidates_created_idx ON served_candidates (created_at);
