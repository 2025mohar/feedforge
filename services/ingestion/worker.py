"""HN ingestion worker.

Polls Hacker News for new stories and upserts them into Postgres.
Runs as a long-lived process; intended to run as a single replica for now,
but stateless aside from Postgres so it can be scaled with leader election later.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.config import settings
from common.db import get_session
from common.logging import get_logger, setup_logging
from common.models import Item

from .hn_client import HNClient

log = get_logger(__name__)


def _to_row(raw: dict) -> dict | None:
    if raw.get("deleted") or raw.get("dead"):
        return None
    if raw.get("type") not in {"story", "job"}:
        return None
    if not raw.get("title"):
        return None
    return {
        "id": raw["id"],
        "type": raw["type"],
        "title": raw.get("title"),
        "url": raw.get("url"),
        "text": raw.get("text"),
        "author": raw.get("by"),
        "score": raw.get("score") or 0,
        "descendants": raw.get("descendants") or 0,
        "created_at": datetime.fromtimestamp(raw["time"], tz=timezone.utc),
    }


def _upsert(rows: list[dict]) -> int:
    if not rows:
        return 0
    with get_session() as s:
        stmt = pg_insert(Item).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[Item.id],
            set_={
                "score": stmt.excluded.score,
                "descendants": stmt.excluded.descendants,
                "title": stmt.excluded.title,
                "url": stmt.excluded.url,
                "text": stmt.excluded.text,
            },
        )
        s.execute(stmt)
    return len(rows)


async def poll_once(client: HNClient) -> int:
    ids = (await client.new_stories())[: settings.ingest_batch_size]
    if not ids:
        return 0
    raw_items = await client.items(ids)
    rows = [r for r in (_to_row(x) for x in raw_items) if r]
    n = _upsert(rows)
    log.info("ingest: fetched=%d kept=%d", len(raw_items), n)
    return n


async def run() -> None:
    setup_logging()
    client = HNClient()
    try:
        while True:
            try:
                await poll_once(client)
            except Exception as e:
                log.exception("poll failed: %s", e)
            await asyncio.sleep(settings.ingest_poll_interval_sec)
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(run())
