# Postmortem: A lost-update race condition in a recommendation engine

While stress-testing [FeedForge](https://github.com/2025mohar/feedforge) — a personalized HN feed I was building as a portfolio project — I found a concurrency bug where **28 of 30 concurrent clicks silently produced no effect.** Here's how I found it, what was wrong, and the fix I chose.

## The setup

FeedForge maintains a per-user "interest vector" as the running mean of items a user has clicked. The relevant code path looked like this:

```python
def update_user_vector_on_click(user_id: str, item_id: int) -> None:
    with get_session() as s:
        item_vec = s.execute(
            "SELECT embedding FROM item_embeddings WHERE item_id = :i",
            {"i": item_id},
        ).first()[0]

        existing = s.get(UserEmbedding, user_id)
        if existing is None:
            new_vec, n = item_vec, 1
        else:
            old_vec = existing.embedding
            n = existing.n_events + 1
            new_vec = (old_vec * existing.n_events + item_vec) / n

        s.execute(
            "INSERT INTO user_embeddings ... ON CONFLICT (user_id) DO UPDATE ...",
            {"user_id": user_id, "embedding": new_vec, "n_events": n},
        )
```

Classic read-modify-write. Looks fine for one click at a time.

## How I found the bug

I wrote a chaos test that hammers the API:

```python
async def test_race_condition(base, cookie, item_id, n=30):
    headers = {"Origin": base, "Cookie": f"ff_session={cookie}"}
    async with httpx.AsyncClient(base_url=base) as c:
        await asyncio.gather(*(post_event(c, item_id, headers) for _ in range(n)))
```

After 30 concurrent click events for the same user, I checked the DB:

```sql
SELECT n_events FROM user_embeddings WHERE user_id = 'u_l8A4...';
-- Result: n_events = 2

SELECT COUNT(*) FROM events WHERE user_id = 'u_l8A4...' AND event_type='click';
-- Result: 30
```

**30 clicks logged. n_events = 2.** Twenty-eight updates lost.

## The diagnosis

This is a textbook **lost update** race:

```
T0  Request A: SELECT n_events → 0
T1  Request B: SELECT n_events → 0       ← both see baseline of 0
T2  Request A: compute new_vec, n=1
T3  Request B: compute new_vec, n=1       ← against the same baseline
T4  Request A: UPDATE SET n_events=1
T5  Request B: UPDATE SET n_events=1       ← overwrites A's value
```

`ON CONFLICT DO UPDATE` doesn't save you here — the math happens *outside* the database, in Python. By the time both writes hit the conflict resolution, both have already computed answers against the same stale state.

## Why I didn't take the obvious fix

The first instinct was to do the running-mean math inside a single SQL upsert using pgvector's arithmetic:

```sql
INSERT INTO user_embeddings (user_id, embedding, n_events) ...
ON CONFLICT (user_id) DO UPDATE SET
    embedding = (user_embeddings.embedding * user_embeddings.n_events
                 + EXCLUDED.embedding) / (user_embeddings.n_events + 1),
    n_events = user_embeddings.n_events + 1;
```

This works *if* pgvector supports scalar arithmetic on vectors. I tested:

```
postgres=# SELECT ARRAY[1.0,2.0]::vector * 5;
ERROR:  operator does not exist: vector * integer
postgres=# SELECT ARRAY[1.0,2.0]::vector * 5.0;
ERROR:  operator does not exist: vector * numeric
```

As of pgvector 0.8.2, `vector * scalar` doesn't exist — only `vector * vector` (element-wise). You can hack around it with `array_fill(scalar, ARRAY[384])::vector`, but that hardcodes the dimension and reads like a hieroglyph.

## The fix I used

Postgres advisory locks. They're cheap, transaction-scoped, and they serialize concurrent updates *per user* without contending across users:

```python
def update_user_vector_on_click(user_id: str, item_id: int) -> None:
    with get_session() as s:
        # Take per-user lock; auto-released on commit
        s.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:u))"),
            {"u": user_id},
        )

        # Now safe to read-modify-write
        # ... existing logic ...
```

`hashtext(user_id)` reduces the string to a bigint (the only key type advisory locks accept). Two concurrent clicks from the same user produce the same lock key and queue behind each other. Different users hash to different keys (with rare harmless collisions) and don't contend.

After the fix:

```
n_events = 30
click_events_logged = 30
```

Bug confirmed dead.

## The regression test

To make sure no one (including future me) silently removes the lock:

```python
def test_concurrent_clicks_dont_lose_updates():
    user_id = "u_race_test_user"
    ensure_user(user_id)
    N = 20
    threads = [
        threading.Thread(target=lambda: update_user_vector_on_click(user_id, item_id))
        for _ in range(N)
    ]
    for t in threads: t.start()
    for t in threads: t.join()

    with get_session() as s:
        n = s.execute(
            text("SELECT n_events FROM user_embeddings WHERE user_id = :u"),
            {"u": user_id},
        ).scalar()
    assert n == N
```

Runs in CI. If the lock ever disappears, this test goes red immediately.

## Lessons

1. **Stress test before you ship.** This bug was invisible at single-user QA pace. It took 30 concurrent clicks from the same user to surface — a pattern that occurs in practice when someone double-taps, when bots click, or when retries fire.

2. **Read-modify-write is a code smell.** Any time the math happens in application code between a `SELECT` and an `UPDATE`, you have a lost-update problem unless something else (a lock, a CAS check, a single atomic SQL statement) prevents it.

3. **Pick the simple fix when it works.** I was briefly tempted by the pgvector-arithmetic upsert — it's elegant — but advisory locks were one line, easier to read, and required no version-pinning of pgvector features. Engineering value > clever value.

4. **Regression tests pin the fix.** Every concurrency fix needs a test that fails without the fix. Otherwise you'll find it again in 6 months when someone refactors.

---

*Source: [services/api/user_vector.py](https://github.com/2025mohar/feedforge/blob/main/services/api/user_vector.py) · [Regression test](https://github.com/2025mohar/feedforge/blob/main/tests/test_user_vector_race.py) · [Full project](https://github.com/2025mohar/feedforge)*
