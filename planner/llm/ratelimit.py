"""Per-model client-side rate limiting.

A sliding 60-second window over requests and tokens. Each call reserves its
worst case up front (estimated input + max output tokens) so that N parallel
callers can never jointly exceed the configured limits. When the response
arrives the reservation is replaced with the actual token count.

Limits are per process: the service runs a single async worker. Running
several replicas would need a shared store (e.g. Redis) for these counters.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Callable


class LocalRateLimited(Exception):
    def __init__(self, wait_s: float):
        super().__init__(f"local rate limit: would need to wait {wait_s:.1f}s")
        self.wait_s = wait_s


class Ticket:
    __slots__ = ("entry",)

    def __init__(self, entry: list):
        self.entry = entry  # [timestamp, tokens]


class RateLimiter:
    def __init__(self, rpm: int, tpm: int, max_concurrency: int | None = None,
                 window_s: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.rpm = rpm
        self.tpm = tpm
        self.window = window_s
        self.clock = clock
        self._events: deque[list] = deque()
        self._lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(max_concurrency) if max_concurrency else None
        self._blocked_until = 0.0  # set when the provider itself says 429
        # observability
        self.max_requests_in_window = 0
        self.max_tokens_in_window = 0

    def _prune(self, now: float) -> None:
        while self._events and self._events[0][0] <= now - self.window:
            self._events.popleft()

    def _tokens(self) -> int:
        return sum(e[1] for e in self._events)

    def _wait_needed(self, now: float, tokens: int) -> float:
        wait = max(0.0, self._blocked_until - now)
        if len(self._events) >= self.rpm:
            oldest_needed = self._events[len(self._events) - self.rpm]
            wait = max(wait, oldest_needed[0] + self.window - now)
        used = self._tokens()
        if used + tokens > self.tpm:
            # free tokens in time order until the request fits
            excess = used + tokens - self.tpm
            for t, n in self._events:
                excess -= n
                if excess <= 0:
                    wait = max(wait, t + self.window - now)
                    break
        return wait

    async def acquire(self, tokens: int, max_wait_s: float) -> Ticket:
        tokens = max(1, min(int(tokens), self.tpm))  # a single huge request may still run alone
        deadline = self.clock() + max_wait_s
        while True:
            async with self._lock:
                now = self.clock()
                self._prune(now)
                wait = self._wait_needed(now, tokens)
                if wait <= 0:
                    entry = [now, tokens]
                    self._events.append(entry)
                    self.max_requests_in_window = max(self.max_requests_in_window, len(self._events))
                    self.max_tokens_in_window = max(self.max_tokens_in_window, self._tokens())
                    return Ticket(entry)
            if now + wait > deadline:
                raise LocalRateLimited(wait)
            await asyncio.sleep(min(wait, deadline - now) + 0.005)

    def settle(self, ticket: Ticket, actual_tokens: int) -> None:
        """Replace the worst-case reservation with the real count (never above it is
        needed for correctness, but providers occasionally over-run max_tokens)."""
        ticket.entry[1] = max(1, int(actual_tokens))

    def block_for(self, seconds: float) -> None:
        """The provider returned 429: stop sending to it for a while."""
        self._blocked_until = max(self._blocked_until, self.clock() + seconds)

    def concurrency(self):
        return self._sem if self._sem else _NullCtx()


class _NullCtx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False
