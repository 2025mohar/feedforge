"""Final-stage ranker.

Loads a LightGBM model from disk if available; otherwise falls back to a
hand-tuned heuristic so the system stays usable on day one (cold-start).
"""
from __future__ import annotations

import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np

from common.config import settings
from common.logging import get_logger

log = get_logger(__name__)

try:
    import lightgbm as lgb
except ImportError:  # pragma: no cover
    lgb = None  # type: ignore


@dataclass
class RankFeatures:
    similarity: float       # cosine sim to user vec (0 if unknown)
    log_score: float        # log(1 + HN score)
    log_comments: float     # log(1 + descendants)
    age_hours: float        # how stale
    is_ann_candidate: float # 1 if pulled by vector search, else 0


def featurize(rows: Sequence[dict]) -> np.ndarray:
    out = np.zeros((len(rows), 5), dtype=np.float32)
    now = datetime.now(timezone.utc)
    for i, r in enumerate(rows):
        age_h = max((now - r["created_at"]).total_seconds() / 3600.0, 0.0)
        out[i] = [
            r.get("similarity") or 0.0,
            math.log1p(r.get("score") or 0),
            math.log1p(r.get("descendants") or 0),
            age_h,
            1.0 if r.get("source") == "ann" else 0.0,
        ]
    return out


class Ranker:
    def __init__(self) -> None:
        self.model = None
        self._load()

    def _load(self) -> None:
        if lgb is None:
            return
        path = settings.ranker_model_path
        if os.path.exists(path):
            try:
                self.model = lgb.Booster(model_file=path)
                log.info("ranker: loaded model from %s", path)
            except Exception as e:
                log.warning("ranker: failed to load %s: %s", path, e)

    def score(self, rows: Sequence[dict]) -> np.ndarray:
        return self.score_features(featurize(rows))

    def score_features(self, X: np.ndarray) -> np.ndarray:
        if not len(X):
            return np.zeros(0, dtype=np.float32)
        if self.model is not None:
            return self.model.predict(X)
        return self._heuristic(X)

    @staticmethod
    def _heuristic(X: np.ndarray) -> np.ndarray:
        # Decay popularity with age, lift by similarity & ANN match.
        sim, log_score, log_comm, age_h, ann = X[:, 0], X[:, 1], X[:, 2], X[:, 3], X[:, 4]
        time_decay = np.exp(-age_h / 18.0)  # ~18h half-life
        return (
            0.5 * sim
            + 0.3 * log_score * time_decay
            + 0.1 * log_comm * time_decay
            + 0.1 * ann
        ).astype(np.float32)


_ranker_singleton: Ranker | None = None


def get_ranker() -> Ranker:
    global _ranker_singleton
    if _ranker_singleton is None:
        _ranker_singleton = Ranker()
    return _ranker_singleton
