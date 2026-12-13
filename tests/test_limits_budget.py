import asyncio
import threading
import time

import pytest

from planner.config import Limits, ModelSpec, Price
from planner.errors import BudgetExhausted, RequestBudgetExceeded
from planner.llm.budget import BudgetLedger, RequestBudget
from planner.llm.ratelimit import LocalRateLimited, RateLimiter


def spec(pin=1.0, pout=2.0):
    return ModelSpec(id="m", api="openai", base_url="http://x/v1", model="m",
                     price_per_million_tokens=Price(input=pin, output=pout),
                     limits=Limits(requests_per_minute=10, tokens_per_minute=1000))


async def test_rpm_never_exceeded_under_parallel_load():
    lim = RateLimiter(rpm=5, tpm=10**9, window_s=0.5)
    starts = []

    async def one():
        await lim.acquire(10, max_wait_s=10)
        starts.append(time.monotonic())

    t0 = time.monotonic()
    await asyncio.gather(*(one() for _ in range(15)))
    assert lim.max_requests_in_window <= 5
    assert time.monotonic() - t0 >= 1.0  # 15 requests at 5 / 0.5s need >= 2 windows
    starts.sort()
    for i in range(len(starts) - 5):  # any 6 consecutive starts span at least one window
        assert starts[i + 5] - starts[i] >= 0.5 - 0.02


async def test_tpm_limit_and_settle():
    lim = RateLimiter(rpm=1000, tpm=100, window_s=0.4)
    t = await lim.acquire(80, max_wait_s=1)
    lim.settle(t, 20)  # actual usage was lower: frees capacity
    await lim.acquire(70, max_wait_s=0.01)  # fits now (20 + 70 <= 100)
    with pytest.raises(LocalRateLimited):
        await lim.acquire(50, max_wait_s=0.01)


async def test_provider_429_blocks():
    lim = RateLimiter(rpm=1000, tpm=10**6, window_s=1)
    lim.block_for(0.3)
    with pytest.raises(LocalRateLimited):
        await lim.acquire(1, max_wait_s=0.1)
    await lim.acquire(1, max_wait_s=1)


def test_global_budget_never_overspent_under_threads():
    ledger = BudgetLedger(total_usd=0.01)
    m = spec()
    refused = []

    def worker():
        rb = RequestBudget(ledger, cap_usd=None)
        for _ in range(50):
            try:
                r = rb.reserve(m, 1000, 500)  # up to $0.002 each
            except BudgetExhausted:
                refused.append(1)
                continue
            rb.settle(r, 900, 400)  # actual $0.0017

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    snap = ledger.snapshot()
    assert snap["spent_usd"] <= 0.01 + 1e-12
    assert snap["reserved_usd"] == pytest.approx(0, abs=1e-12)
    assert refused
    # totals are exact: every settled call added exactly 900/400 tokens
    assert snap["input_tokens"] == snap["calls"] * 900
    assert snap["spent_usd"] == pytest.approx(snap["calls"] * 0.0017)


def test_request_cap():
    ledger = BudgetLedger(total_usd=10)
    rb = RequestBudget(ledger, cap_usd=0.003)
    r = rb.reserve(spec(), 1000, 500)  # 0.002
    with pytest.raises(RequestBudgetExceeded):
        rb.reserve(spec(), 1000, 500)  # would make 0.004 > 0.003 while the first is in flight
    rb.settle(r, 100, 100)  # actual 0.0003
    rb.reserve(spec(), 1000, 500)  # now fits
    assert ledger.snapshot()["spent_usd"] == pytest.approx(0.0003)


def test_ledger_persists(tmp_path):
    p = tmp_path / "ledger.json"
    led = BudgetLedger(1.0, p)
    rb = RequestBudget(led, None)
    rb.settle(rb.reserve(spec(), 1000, 1000), 1000, 1000)
    again = BudgetLedger(1.0, p)
    assert again.snapshot()["spent_usd"] == pytest.approx(0.003)
