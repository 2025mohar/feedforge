"""Maintains a user embedding as the running mean of items they've clicked.

Concurrency
-----------
A naive read-modify-write loses updates under concurrent clicks from the
same user. Stress testing surfaced this as ~28 of 30 concurrent clicks
producing lost updates.

This module fixes that by serializing updates *per user* via Postgres
advisory locks. The lock key is derived from `hashtext(user_id)`, so
distinct users never contend; only concurrent requests for the same user
queue up. The lock is held for the transaction's duration and released
automatically on commit/rollback. Hash collisions across user_ids are
possible but only cause harmless extra serialization, never lost updates.

We deliberately avoid `INSERT ... ON CONFLICT DO UPDATE SET embedding = <math>`
even though that's an attractive one-shot, because pgvector 0.8 doesn't
expose a `vector * scalar` operator — the arithmetic has to happen in
Python or via array_fill gymnastics, neither of which beats the clarity
of an advisory-locked read-modify-write.
"""
from __future__ import annotations

import numpy as np
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.config import settings
from common.db import get_session
from common.models import User, UserEmbedding


def get_user_vector(user_id: str) -> np.ndarray | None:
    with get_session() as s:
        row = s.get(UserEmbedding, user_id)
        if row is None:
            return None
        return np.asarray(row.embedding, dtype=np.float32)


def ensure_user(user_id: str) -> None:
    with get_session() as s:
        ins = pg_insert(User).values(id=user_id).on_conflict_do_nothing(index_elements=[User.id])
        s.execute(ins)


def _parse_vec(raw) -> list[float]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        return [float(x) for x in raw.strip("[]").split(",") if x]
    return list(raw)


def update_user_vector_on_click(user_id: str, item_id: int) -> None:
    """Incorporate one click into the user's running-mean embedding.

    Serialized per user via pg_advisory_xact_lock so concurrent requests
    don't lose updates.
    """
    with get_session() as s:
        # Take per-user advisory lock; auto-released when txn commits.
        s.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:u))"),
            {"u": user_id},
        )

        item_row = s.execute(
            text("SELECT embedding FROM item_embeddings WHERE item_id = :i"),
            {"i": item_id},
        ).first()
        if item_row is None:
            return
        item_vec = np.asarray(_parse_vec(item_row[0]), dtype=np.float32)

        existing = s.execute(
            text("SELECT embedding, n_events FROM user_embeddings WHERE user_id = :u"),
            {"u": user_id},
        ).first()

        if existing is None:
            new_vec = item_vec
            new_n = 1
        else:
            old_vec = np.asarray(_parse_vec(existing[0]), dtype=np.float32)
            old_n = int(existing[1])
            new_vec = (old_vec * old_n + item_vec) / (old_n + 1)
            new_n = old_n + 1

        s.execute(
            text(
                """
                INSERT INTO user_embeddings (user_id, embedding, n_events, updated_at)
                VALUES (:u, :emb, :n, NOW())
                ON CONFLICT (user_id) DO UPDATE SET
                    embedding = EXCLUDED.embedding,
                    n_events = EXCLUDED.n_events,
                    updated_at = NOW();
                """
            ),
            {"u": user_id, "emb": new_vec.tolist(), "n": new_n},
        )


# Silence unused warning; settings.embed_dim implied dimension of stored vectors.
_ = settings.embed_dim
