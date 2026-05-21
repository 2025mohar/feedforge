"""Embedding worker.

Scans for items with embedded_at IS NULL, batches them, computes embeddings,
upserts into item_embeddings, and stamps items.embedded_at.

Idempotent and crash-safe: on restart, picks up wherever it left off.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.config import settings
from common.db import get_session
from common.logging import get_logger, setup_logging
from common.models import Item, ItemEmbedding

from .encoder import encode

log = get_logger(__name__)

BATCH_SIZE = 64
IDLE_SLEEP_SEC = 10


def _build_text(item: Item) -> str:
    parts = [item.title or "", item.text or ""]
    return " ".join(p.strip() for p in parts if p)[:2000]


def embed_batch() -> int:
    with get_session() as s:
        stmt = (
            select(Item)
            .where(Item.embedded_at.is_(None))
            .order_by(Item.created_at.desc())
            .limit(BATCH_SIZE)
        )
        items = list(s.scalars(stmt))
        if not items:
            return 0

        texts = [_build_text(i) for i in items]
        vecs = encode(texts)

        rows = [
            {"item_id": item.id, "embedding": vec.tolist()}
            for item, vec in zip(items, vecs, strict=True)
        ]
        ins = pg_insert(ItemEmbedding).values(rows)
        ins = ins.on_conflict_do_update(
            index_elements=[ItemEmbedding.item_id],
            set_={"embedding": ins.excluded.embedding, "updated_at": datetime.now(timezone.utc)},
        )
        s.execute(ins)

        s.execute(
            update(Item)
            .where(Item.id.in_([i.id for i in items]))
            .values(embedded_at=datetime.now(timezone.utc))
        )
        return len(items)


def run() -> None:
    setup_logging()
    log.info("embedder starting, model=%s dim=%d", settings.embed_model, settings.embed_dim)
    while True:
        try:
            n = embed_batch()
            if n == 0:
                time.sleep(IDLE_SLEEP_SEC)
            else:
                log.info("embedded batch of %d", n)
        except Exception:
            log.exception("embed batch failed; sleeping")
            time.sleep(IDLE_SLEEP_SEC)


if __name__ == "__main__":
    run()
