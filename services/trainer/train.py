"""Trains a LightGBM ranker on logged user feedback.

Each candidate served is one example, labeled by clicks on the same feed
within one day. Training uses the exact feature vector captured at serving time.

Run periodically (cron / Airflow / GitHub Actions). On success, writes the
booster to the path the API reads at startup.
"""
from __future__ import annotations

import os
from tempfile import NamedTemporaryFile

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
    sql = text("""
        SELECT sc.features, sc.created_at AS event_at, EXISTS (
            SELECT 1 FROM events e
            WHERE e.feed_id = sc.feed_id AND e.item_id = sc.item_id
              AND e.user_id = sc.user_id AND e.event_type = 'click'
              AND e.created_at BETWEEN sc.created_at AND sc.created_at + INTERVAL '1 day'
        ) AS clicked
        FROM served_candidates sc
        WHERE sc.created_at BETWEEN NOW() - INTERVAL '30 days' AND NOW() - INTERVAL '1 day'
        ORDER BY sc.created_at, sc.feed_id, sc.item_id
    """)
    with get_session() as s:
        return pd.DataFrame(s.execute(sql).mappings().all())


def train() -> None:
    setup_logging()
    df = build_dataset()
    if df.empty:
        log.warning("no events; nothing to train")
        return
    n_clicks = df["clicked"].sum()
    log.info("training rows=%d clicks=%d", len(df), int(n_clicks))
    if n_clicks < 20:
        log.warning("too few clicks (%d); skipping", int(n_clicks))
        return

    # Keep every candidate from a served feed on the same side of the split.
    cutoff = df["event_at"].iloc[int(len(df) * 0.8)]
    train_rows = df[df["event_at"] < cutoff]
    val_rows = df[df["event_at"] >= cutoff]
    if train_rows["clicked"].nunique() < 2 or val_rows["clicked"].nunique() < 2:
        log.warning("time split must contain clicks and non-clicks on both sides; skipping")
        return

    dtrain = lgb.Dataset(
        np.asarray(train_rows["features"].tolist(), dtype=np.float32),
        label=train_rows["clicked"].to_numpy(dtype=np.int32),
    )
    dval = lgb.Dataset(
        np.asarray(val_rows["features"].tolist(), dtype=np.float32),
        label=val_rows["clicked"].to_numpy(dtype=np.int32),
        reference=dtrain,
    )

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
    with NamedTemporaryFile(
        dir=os.path.dirname(settings.ranker_model_path) or ".", delete=False
    ) as pending:
        temporary_path = pending.name
    try:
        booster.save_model(temporary_path)
        os.replace(temporary_path, settings.ranker_model_path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)
    log.info("saved ranker -> %s", settings.ranker_model_path)


if __name__ == "__main__":
    train()
