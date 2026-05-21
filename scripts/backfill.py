"""One-shot script to backfill the most recent N HN stories.

Usage:
    python -m scripts.backfill --limit 500
"""
from __future__ import annotations

import argparse
import asyncio

from common.logging import get_logger, setup_logging
from services.ingestion.hn_client import HNClient
from services.ingestion.worker import _to_row, _upsert

log = get_logger(__name__)


async def main(limit: int) -> None:
    setup_logging()
    client = HNClient()
    try:
        new_ids = await client.new_stories()
        top_ids = await client.top_stories()
        ids = list(dict.fromkeys(top_ids + new_ids))[:limit]
        log.info("backfill: fetching %d items", len(ids))

        # batch to avoid hammering
        BATCH = 100
        total = 0
        for i in range(0, len(ids), BATCH):
            chunk = ids[i : i + BATCH]
            raw = await client.items(chunk)
            rows = [r for r in (_to_row(x) for x in raw) if r]
            total += _upsert(rows)
            log.info("backfill: %d/%d (kept %d)", min(i + BATCH, len(ids)), len(ids), total)
    finally:
        await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args()
    asyncio.run(main(args.limit))
