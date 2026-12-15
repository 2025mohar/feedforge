"""Candidate generation: pulls a set of plausible items for a user.

Two strategies merged:
  1. ANN vector search against the user's interest embedding.
  2. Recency/popularity fallback (handles cold start + freshness).

Returns at most `k` distinct item ids.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sqlalchemy import text

from common.config import settings
from common.db import get_session


@dataclass
class Candidate:
    item_id: int
    similarity: float | None  # cosine sim; None if from popularity branch
    source: str                # "ann" | "popular"


def _ann_candidates(user_vec: np.ndarray, k: int) -> list[Candidate]:
    vec_literal = "[" + ",".join(f"{x:.6f}" for x in user_vec) + "]"
    sql = text(
        """
        SELECT ie.item_id, 1 - (ie.embedding <=> :vec) AS sim
        FROM item_embeddings ie
        JOIN items i ON i.id = ie.item_id
        WHERE i.created_at > NOW() - INTERVAL '7 days'
        ORDER BY ie.embedding <=> :vec
        LIMIT :k
        """
    )
    with get_session() as s:
        rows = s.execute(sql, {"vec": vec_literal, "k": k}).all()
    return [Candidate(item_id=r[0], similarity=float(r[1]), source="ann") for r in rows]


def _popular_candidates(k: int) -> list[Candidate]:
    sql = text(
        """
        SELECT id
        FROM items
        WHERE (:demo_snapshot OR created_at > NOW() - INTERVAL '3 days')
          AND embedded_at IS NOT NULL
        ORDER BY score DESC NULLS LAST, created_at DESC
        LIMIT :k
        """
    )
    with get_session() as s:
        rows = s.execute(sql, {"k": k, "demo_snapshot": settings.demo_snapshot}).all()
    return [Candidate(item_id=r[0], similarity=None, source="popular") for r in rows]


def generate(user_vec: np.ndarray | None, k: int = 200) -> list[Candidate]:
    out: dict[int, Candidate] = {}
    if user_vec is not None:
        for c in _ann_candidates(user_vec, k):
            out[c.item_id] = c
    for c in _popular_candidates(k):
        out.setdefault(c.item_id, c)
    return list(out.values())[:k]
