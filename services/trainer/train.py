"""Trains a LightGBM ranker on logged user feedback.

Approach: treat impressions as negatives and clicks as positives within a
session-like window per user. Each (user, item) pair becomes one example;
features mirror those used at serving time so train/serve consistency holds.

Run periodically (cron / Airflow / GitHub Actions). On success, writes the
booster to the path the API reads at startup.
"""
from __future__ import annotations

import math
import os
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sqlalchemy import text

from common.config import settings
from common.db import get_session
from common.logging import get_logger, setup_logging

try:
    import lightgbm as lgb
except ImportError as e:  # pragma: no cover
    raise SystemExit("lightgbm not installed; pip install lightgbm") from e

log = get_logger(__name__)


def build_dataset() -> pd.DataFrame:
    sql = text(
        """
        SELECT
            e.user_id,
            e.item_id,
            e.event_type,
            e.rank_position,
            e.created_at AS event_at,
            i.created_at AS item_created_at,
            i.score AS hn_score,
            i.descendants AS hn_comments,
            ue.embedding AS user_embedding,
            ie.embedding AS item_embedding
        FROM events e
        JOIN items i              ON i.id = e.item_id
        LEFT JOIN user_embeddings ue ON ue.user_id = e.user_id
        LEFT JOIN item_embeddings ie ON ie.item_id = e.item_id
        WHERE e.event_type IN ('impression', 'click')
          AND e.created_at > NOW() - INTERVAL '30 days'
        """
    )
    with get_session() as s:
        rows = s.execute(sql).mappings().all()
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows)


def _cosine(a, b) -> float:
    if a is None or b is None:
        return 0.0
    av = np.asarray(_to_list(a), dtype=np.float32)
    bv = np.asarray(_to_list(b), dtype=np.float32)
    if av.size == 0 or bv.size == 0:
        return 0.0
    na = np.linalg.norm(av) or 1.0
    nb = np.linalg.norm(bv) or 1.0
    return float(np.dot(av, bv) / (na * nb))


def _to_list(raw):
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        return [float(x) for x in raw.strip("[]").split(",") if x]
    return list(raw)


def featurize(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    now = datetime.now(timezone.utc)
    rows = []
    labels = []
    for _, r in df.iterrows():
        sim = _cosine(r["user_embedding"], r["item_embedding"])
        age_h = max((now - r["item_created_at"]).total_seconds() / 3600.0, 0.0)
        rows.append(
            [
                sim,
                math.log1p(r["hn_score"] or 0),
                math.log1p(r["hn_comments"] or 0),
                age_h,
                1.0 if sim > 0 else 0.0,  # proxy for is_ann
            ]
        )
        labels.append(1 if r["event_type"] == "click" else 0)
    return np.asarray(rows, dtype=np.float32), np.asarray(labels, dtype=np.int32)


def train() -> None:
    setup_logging()
    df = build_dataset()
    if df.empty:
        log.warning("no events; nothing to train")
        return
    n_clicks = (df["event_type"] == "click").sum()
    log.info("training rows=%d clicks=%d", len(df), int(n_clicks))
    if n_clicks < 20:
        log.warning("too few clicks (%d); skipping", int(n_clicks))
        return

    X, y = featurize(df)

    # simple time-based split (last 20% by event_at)
    df_sorted = df.sort_values("event_at")
    cutoff = int(len(df_sorted) * 0.8)
    train_idx = df_sorted.index[:cutoff]
    val_idx = df_sorted.index[cutoff:]

    dtrain = lgb.Dataset(X[train_idx], label=y[train_idx])
    dval = lgb.Dataset(X[val_idx], label=y[val_idx], reference=dtrain)

    params = {
        "objective": "binary",
        "metric": ["auc", "binary_logloss"],
        "learning_rate": 0.05,
        "num_leaves": 31,
        "feature_fraction": 0.9,
        "min_data_in_leaf": 20,
        "verbose": -1,
    }
    booster = lgb.train(
        params,
        dtrain,
        num_boost_round=300,
        valid_sets=[dval],
        callbacks=[lgb.early_stopping(20), lgb.log_evaluation(period=50)],
    )

    os.makedirs(os.path.dirname(settings.ranker_model_path) or ".", exist_ok=True)
    booster.save_model(settings.ranker_model_path)
    log.info("saved ranker -> %s", settings.ranker_model_path)


if __name__ == "__main__":
    train()
