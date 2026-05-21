"""Smoke tests for the heuristic ranker — runs without DB or model."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services.api.ranker import Ranker


def test_heuristic_prefers_similar_recent_items():
    now = datetime.now(timezone.utc)
    rows = [
        {  # high-sim, recent, decent score
            "similarity": 0.9,
            "score": 80,
            "descendants": 30,
            "created_at": now - timedelta(hours=2),
            "source": "ann",
        },
        {  # low-sim, old, viral
            "similarity": 0.1,
            "score": 500,
            "descendants": 300,
            "created_at": now - timedelta(hours=72),
            "source": "popular",
        },
    ]
    r = Ranker()
    scores = r.score(rows)
    assert scores[0] > scores[1], f"expected recent+similar to win, got {scores}"


def test_empty_input():
    r = Ranker()
    assert r.score([]).shape == (0,)
