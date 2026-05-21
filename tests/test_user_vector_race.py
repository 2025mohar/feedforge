"""Regression test for the concurrent-clicks lost-update bug.

If this test fails, the per-user advisory lock was removed or weakened
and the running mean is no longer race-safe. See user_vector.py docstring.

Requires a live Postgres with pgvector at the URL in settings.postgres_url.
Skipped when the DB isn't reachable so the test suite stays green for
contributors without infra.
"""
from __future__ import annotations

import os
import threading

import pytest
from sqlalchemy import text

from common.db import get_session

pytestmark = pytest.mark.skipif(
    os.environ.get("SKIP_DB_TESTS") == "1",
    reason="DB tests skipped via SKIP_DB_TESTS=1",
)


def _db_available() -> bool:
    try:
        with get_session() as s:
            s.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _db_available(), reason="Postgres not reachable")
def test_concurrent_clicks_dont_lose_updates():
    from services.api.user_vector import ensure_user, update_user_vector_on_click

    user_id = "u_race_test_user"

    # Grab any item that already has an embedding
    with get_session() as s:
        row = s.execute(text("SELECT item_id FROM item_embeddings LIMIT 1")).first()
    if row is None:
        pytest.skip("no item_embeddings to test against")
    item_id = int(row[0])

    # Clean slate. The route handler calls ensure_user() before
    # update_user_vector_on_click() — mirror that here so the FK constraint
    # on user_embeddings.user_id is satisfied.
    with get_session() as s:
        s.execute(text("DELETE FROM user_embeddings WHERE user_id = :u"), {"u": user_id})
        s.execute(text("DELETE FROM users WHERE id = :u"), {"u": user_id})
    ensure_user(user_id)

    N = 20
    errors: list[Exception] = []

    def worker():
        try:
            update_user_vector_on_click(user_id, item_id)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"workers raised: {errors}"

    with get_session() as s:
        n = s.execute(
            text("SELECT n_events FROM user_embeddings WHERE user_id = :u"),
            {"u": user_id},
        ).scalar()
    assert n == N, f"expected n_events={N} after {N} concurrent clicks, got {n}"

    # Cleanup
    with get_session() as s:
        s.execute(text("DELETE FROM user_embeddings WHERE user_id = :u"), {"u": user_id})
        s.execute(text("DELETE FROM users WHERE id = :u"), {"u": user_id})
