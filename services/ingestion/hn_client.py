"""Thin async client over the Hacker News firebase API."""
from __future__ import annotations

import asyncio
from typing import Any

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from common.config import settings
from common.logging import get_logger

log = get_logger(__name__)


class HNClient:
    def __init__(self, base_url: str | None = None, concurrency: int = 16) -> None:
        self.base_url = base_url or settings.hn_api_base
        self._semaphore = asyncio.Semaphore(concurrency)
        self._client = httpx.AsyncClient(timeout=10.0)

    async def close(self) -> None:
        await self._client.aclose()

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=0.5, max=4))
    async def _get(self, path: str) -> Any:
        async with self._semaphore:
            r = await self._client.get(f"{self.base_url}/{path}")
            r.raise_for_status()
            return r.json()

    async def max_item_id(self) -> int:
        return int(await self._get("maxitem.json"))

    async def new_stories(self) -> list[int]:
        data = await self._get("newstories.json")
        return list(data or [])

    async def top_stories(self) -> list[int]:
        data = await self._get("topstories.json")
        return list(data or [])

    async def item(self, item_id: int) -> dict[str, Any] | None:
        data = await self._get(f"item/{item_id}.json")
        return data if isinstance(data, dict) else None

    async def items(self, item_ids: list[int]) -> list[dict[str, Any]]:
        results = await asyncio.gather(*(self.item(i) for i in item_ids), return_exceptions=True)
        out: list[dict[str, Any]] = []
        for r in results:
            if isinstance(r, dict):
                out.append(r)
            elif isinstance(r, Exception):
                log.warning("item fetch failed: %s", r)
        return out
