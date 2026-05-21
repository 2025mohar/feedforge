"""Stress + chaos tests against a running FeedForge API.

Probes for:
  - Throughput under concurrency (does the server stay up?)
  - Latency distribution (any tail-latency spikes / GC pauses?)
  - Race conditions in user_vector updates (lost updates?)
  - Memory growth over many requests
  - Robustness vs. malformed payloads (no 5xx leaks)
  - Graceful degradation when DB pool is saturated

Run:
    python -m scripts.stress --base http://127.0.0.1:8765
"""
from __future__ import annotations

import argparse
import asyncio
import resource
import statistics
import time
from collections import Counter

import httpx


async def warm_session(base: str) -> str:
    """Get an HttpOnly session cookie + return its value."""
    async with httpx.AsyncClient(base_url=base, follow_redirects=False) as c:
        r = await c.get("/feed?k=1", headers={"Origin": base})
        r.raise_for_status()
        cookie = c.cookies.get("ff_session")
        if not cookie:
            raise RuntimeError("no session cookie issued")
        return cookie


async def fetch_feed(c: httpx.AsyncClient, headers: dict) -> tuple[int, float]:
    t0 = time.perf_counter()
    r = await c.get("/feed?k=20", headers=headers)
    return r.status_code, (time.perf_counter() - t0) * 1000


async def post_event(c: httpx.AsyncClient, item_id: int, headers: dict, ev: str = "click") -> int:
    r = await c.post(
        "/event",
        json={"item_id": item_id, "event_type": ev, "rank_position": 1},
        headers=headers,
    )
    return r.status_code


async def get_real_item_id(base: str) -> int:
    async with httpx.AsyncClient(base_url=base) as c:
        r = await c.get("/feed?k=1", headers={"Origin": base})
        return r.json()["items"][0]["item_id"]


def report(label: str, codes: Counter[int], latencies_ms: list[float]) -> None:
    total = sum(codes.values())
    p50 = statistics.median(latencies_ms) if latencies_ms else 0
    if len(latencies_ms) > 20:
        p95 = statistics.quantiles(latencies_ms, n=20)[-1]
    else:
        p95 = latencies_ms[-1] if latencies_ms else 0
    if len(latencies_ms) > 100:
        p99 = statistics.quantiles(latencies_ms, n=100)[-1]
    else:
        p99 = p95
    print(f"  {label:30s}  n={total:5d}  p50={p50:6.1f}ms  p95={p95:6.1f}ms  p99={p99:6.1f}ms")
    for code, n in sorted(codes.items()):
        print(f"      {code}: {n}")


async def test_concurrency(base: str, cookie: str, n: int, parallel: int) -> None:
    print(f"\n── concurrency test: {n} requests, parallel={parallel} ──")
    sem = asyncio.Semaphore(parallel)
    codes: Counter[int] = Counter()
    lats: list[float] = []
    headers = {"Origin": base, "Cookie": f"ff_session={cookie}"}

    async with httpx.AsyncClient(base_url=base, timeout=10.0) as c:
        async def one():
            async with sem:
                try:
                    code, ms = await fetch_feed(c, headers)
                    codes[code] += 1
                    lats.append(ms)
                except Exception as e:
                    codes[type(e).__name__] += 1

        t0 = time.perf_counter()
        await asyncio.gather(*(one() for _ in range(n)))
        elapsed = time.perf_counter() - t0
    rps = n / elapsed
    print(f"  throughput: {rps:.1f} req/s over {elapsed:.2f}s")
    report("GET /feed", codes, lats)


async def test_race_condition(base: str, cookie: str, item_id: int, n: int) -> None:
    """Fire `n` concurrent click events from the SAME user.

    Vector update is read-modify-write. If we lose updates, n_events in the DB
    will be < n after the burst settles. The fix would be SELECT ... FOR UPDATE
    or an UPDATE with a CTE that does the math atomically; this test surfaces
    whether we need it.
    """
    print(f"\n── race test: {n} concurrent clicks from one user ──")
    headers = {"Origin": base, "Cookie": f"ff_session={cookie}"}
    async with httpx.AsyncClient(base_url=base, timeout=10.0) as c:
        codes = await asyncio.gather(
            *(post_event(c, item_id, headers) for _ in range(n))
        )
    counter = Counter(codes)
    print(f"  responses: {dict(counter)}")
    ok = counter.get(200, 0)
    print(f"  fired clicks: {n}, accepted: {ok}")
    # Note: 429s are EXPECTED — rate limit is part of the defense.
    # The interesting check is: did the DB stay consistent? Check via SQL externally.


async def test_malformed(base: str, cookie: str) -> None:
    print("\n── malformed payload test ──")
    headers = {"Origin": base, "Cookie": f"ff_session={cookie}", "Content-Type": "application/json"}
    payloads = [
        b"",
        b"{",
        b"{}",
        b'{"item_id": "not-an-int", "event_type": "click"}',
        b'{"item_id": 1, "event_type": "click", "nested": {"a": [1,2,[3,{"x":"y"}]]}}',
        b'{"item_id": 1.5, "event_type": "click"}',
        b'\x00\x01\x02\x03\x04binary\xff',
        b'{"item_id":1,"event_type":"\\u0000click"}',
        (b'{"item_id":1,"event_type":"click","pad":"' + b"X" * 60_000 + b'"}'),
    ]
    codes: Counter[int] = Counter()
    async with httpx.AsyncClient(base_url=base, timeout=10.0) as c:
        for p in payloads:
            try:
                r = await c.post("/event", content=p, headers=headers)
                codes[r.status_code] += 1
                # Crucially: 5xx means we crashed the handler. 4xx = handled rejection.
                tag = "FAIL" if r.status_code >= 500 else "ok"
                print(f"  {tag} {r.status_code}  {p[:50]!r}{'...' if len(p) > 50 else ''}")
            except Exception as e:
                codes[type(e).__name__] += 1
                print(f"  EXC  {type(e).__name__}  {p[:50]!r}")
    had_5xx = any(c >= 500 for c in codes if isinstance(c, int))
    print(f"  any 5xx? {'YES (BUG)' if had_5xx else 'no'}")


async def test_memory_leak(base: str, cookie: str, n: int) -> None:
    print(f"\n── memory leak test: {n} requests in a tight loop ──")
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    headers = {"Origin": base, "Cookie": f"ff_session={cookie}"}
    async with httpx.AsyncClient(base_url=base, timeout=10.0) as c:
        for _ in range(n):
            await c.get("/feed?k=5", headers=headers)
    rss_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    delta_mb = (rss_after - rss_before) / 1024  # macOS reports in bytes
    if delta_mb < 0:
        delta_mb = (rss_after - rss_before) / (1024 * 1024)
    before_mb = rss_before / 1024 / 1024
    after_mb = rss_after / 1024 / 1024
    print(
        f"  client RSS: before={before_mb:.1f}MB after={after_mb:.1f}MB "
        f"(delta {delta_mb:+.1f}MB)"
    )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--n", type=int, default=200)
    parser.add_argument("--parallel", type=int, default=25)
    args = parser.parse_args()

    print(f"target: {args.base}")
    cookie = await warm_session(args.base)
    print(f"session cookie issued (first 24 chars): {cookie[:24]}...")

    item_id = await get_real_item_id(args.base)
    print(f"target item_id: {item_id}")

    await test_concurrency(args.base, cookie, n=args.n, parallel=args.parallel)
    await test_race_condition(args.base, cookie, item_id, n=30)
    await test_malformed(args.base, cookie)
    await test_memory_leak(args.base, cookie, n=200)


if __name__ == "__main__":
    asyncio.run(main())
