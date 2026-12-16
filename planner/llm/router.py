"""Calls a pipeline step on its model, with retries, backoff, timeouts, a circuit
breaker per model, and fallback down the step's chain of models."""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from planner.config import ModelsConfig, RouterConfig
from planner.errors import (BadModelOutput, BudgetExhausted, DeadlineExceeded, PlannerError,
                            ProviderError, ProviderFatal, ProviderRateLimited, ProviderTimeout,
                            RateLimited, RequestBudgetExceeded, UpstreamError)
from planner.llm.budget import BudgetLedger, RequestBudget, estimate_input_tokens, estimate_tokens
from planner.llm.providers import Completion, Message, Provider
from planner.llm.ratelimit import LocalRateLimited, RateLimiter


@dataclass
class CallRecord:
    step: str
    model: str
    ok: bool
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    error: str | None = None


@dataclass
class RequestContext:
    budget: RequestBudget
    deadline: float  # time.monotonic() deadline for the whole request
    calls: list[CallRecord] = field(default_factory=list)

    def remaining_s(self) -> float:
        return self.deadline - time.monotonic()


class Circuit:
    """Opens after N consecutive failures; lets one trial through after the cooldown."""

    def __init__(self, failures: int, cooldown_s: float):
        self.threshold = failures
        self.cooldown = cooldown_s
        self.consecutive = 0
        self.open_until = 0.0

    def allow(self) -> bool:
        return time.monotonic() >= self.open_until

    def success(self) -> None:
        self.consecutive = 0
        self.open_until = 0.0

    def failure(self) -> None:
        self.consecutive += 1
        if self.consecutive >= self.threshold:
            self.open_until = time.monotonic() + self.cooldown


class Router:
    MAX_ROUNDS = 6

    def __init__(self, models: ModelsConfig, cfg: RouterConfig, ledger: BudgetLedger,
                 transport: httpx.AsyncBaseTransport | None = None,
                 rate_window_s: float = 60.0):
        self.models = models
        self.cfg = cfg
        self.ledger = ledger
        self.http = httpx.AsyncClient(
            transport=transport,
            limits=httpx.Limits(max_connections=256, max_keepalive_connections=64))
        self.providers = {m.id: Provider(m, self.http) for m in models.models}
        self.limiters = {m.id: RateLimiter(m.limits.requests_per_minute, m.limits.tokens_per_minute,
                                           m.limits.max_concurrency, window_s=rate_window_s)
                         for m in models.models}
        self.circuits = {m.id: Circuit(cfg.circuit_failures, cfg.circuit_cooldown_s)
                         for m in models.models}

    async def aclose(self) -> None:
        await self.http.aclose()

    def new_context(self, cap_usd: float | None, deadline_s: float | None = None) -> RequestContext:
        return RequestContext(RequestBudget(self.ledger, cap_usd),
                              time.monotonic() + (deadline_s or self.cfg.request_deadline_s))

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, self.cfg.backoff_max_s)
        d = min(self.cfg.backoff_max_s, self.cfg.backoff_base_s * (2 ** attempt))
        return d * random.uniform(0.5, 1.0)

    async def complete(self, ctx: RequestContext, step: str, chain: list[str],
                       messages: list[Message], *, max_tokens: int, temperature: float = 0.0,
                       json_output: bool = True,
                       parse: Callable[[str], Any] | None = None) -> tuple[Completion, Any]:
        """Run `messages` on the first model of `chain` that succeeds.

        `parse` validates the output (e.g. JSON); a BadModelOutput from it counts as a
        failed attempt, so malformed output is retried and then falls back too.
        """
        budget_error: PlannerError | None = None
        rate_limited = False
        last_error: str = "no model available"
        texts = [m.content for m in messages]
        est_in = estimate_input_tokens(texts)

        # Rounds: first try every model in the chain (each waits at most
        # rate_limit_max_wait_s for capacity). If the only obstacle was our own rate
        # limiter, sleep until the soonest model frees up and go round again, as long
        # as the request deadline allows. Bursts queue instead of failing.
        for _round in range(self.MAX_ROUNDS):
            waits: list[float] = []
            other_failure = False
            for model_id in chain:
                spec = self.models.get(model_id)
                if not spec.available:
                    last_error = f"{model_id}: API key env {spec.api_key_env} not set"
                    continue
                if not self.circuits[model_id].allow():
                    ctx.calls.append(CallRecord(step, model_id, False, error="circuit open"))
                    last_error = f"{model_id}: circuit open"
                    continue
                limiter = self.limiters[model_id]
                out_cap = min(max_tokens, spec.max_output_tokens)

                for attempt in range(self.cfg.max_retries + 1):
                    remaining = ctx.remaining_s()
                    if remaining <= 0.5:
                        raise DeadlineExceeded(f"request deadline reached during step {step!r}")
                    # 1. money first: refuse before spending anything
                    try:
                        res = ctx.budget.reserve(spec, est_in, out_cap)
                    except (RequestBudgetExceeded, BudgetExhausted) as e:
                        budget_error = e  # a cheaper fallback may still fit
                        ctx.calls.append(CallRecord(step, model_id, False, error=e.type))
                        other_failure = True
                        break
                    # 2. rate limit: wait a bounded time, otherwise fall back
                    try:
                        ticket = await limiter.acquire(est_in + out_cap,
                                                       min(self.cfg.rate_limit_max_wait_s, remaining - 0.5))
                    except LocalRateLimited as e:
                        ctx.budget.release(res)
                        rate_limited = True
                        waits.append(e.wait_s)
                        last_error = f"{model_id}: {e}"
                        ctx.calls.append(CallRecord(step, model_id, False, error="local rate limit"))
                        break
                    # 3. the call
                    try:
                        async with limiter.concurrency():
                            comp = await self.providers[model_id].complete(
                                messages, max_tokens=out_cap, temperature=temperature,
                                json_output=json_output,
                                timeout_s=max(1.0, min(spec.timeout_s, ctx.remaining_s() - 0.5)))
                    except ProviderTimeout as e:
                        cost = ctx.budget.charge_worst_case(res)  # may still be billed
                        limiter.settle(ticket, est_in + out_cap)
                        self.circuits[model_id].failure()
                        ctx.calls.append(CallRecord(step, model_id, False, est_in, out_cap, cost, error="timeout"))
                        last_error = str(e)
                        await self._sleep(ctx, self._backoff(attempt, None))
                        continue
                    except ProviderRateLimited as e:
                        ctx.budget.release(res)
                        limiter.settle(ticket, 1)
                        limiter.block_for(e.retry_after or self._backoff(attempt, None))
                        rate_limited = True
                        ctx.calls.append(CallRecord(step, model_id, False, error="429"))
                        last_error = str(e)
                        if attempt < self.cfg.max_retries:
                            await self._sleep(ctx, self._backoff(attempt, e.retry_after))
                        continue
                    except ProviderFatal as e:
                        ctx.budget.release(res)
                        limiter.settle(ticket, 1)
                        self.circuits[model_id].failure()
                        ctx.calls.append(CallRecord(step, model_id, False, error=f"fatal {e.status}"))
                        last_error = str(e)
                        break  # no point retrying the same model
                    except ProviderError as e:
                        ctx.budget.release(res)
                        limiter.settle(ticket, 1)
                        self.circuits[model_id].failure()
                        ctx.calls.append(CallRecord(step, model_id, False, error=f"error {e.status}"))
                        last_error = str(e)
                        await self._sleep(ctx, self._backoff(attempt, e.retry_after))
                        continue

                    tin = comp.input_tokens if comp.input_tokens is not None else est_in
                    tout = comp.output_tokens if comp.output_tokens is not None else estimate_tokens(comp.text)
                    cost = ctx.budget.settle(res, tin, tout)
                    limiter.settle(ticket, tin + tout)
                    try:
                        parsed = parse(comp.text) if parse else comp.text
                    except BadModelOutput as e:
                        self.circuits[model_id].failure()
                        ctx.calls.append(CallRecord(step, model_id, False, tin, tout, cost, comp.latency_ms,
                                                    error="bad output"))
                        last_error = str(e)
                        if model_id != chain[-1] or attempt >= 1:
                            break  # the same prompt at temperature 0 mostly fails again: next model
                        continue
                    self.circuits[model_id].success()
                    ctx.calls.append(CallRecord(step, model_id, True, tin, tout, cost, comp.latency_ms))
                    return comp, parsed

            if other_failure or not waits:  # budget refusals are final; only queue on rate limits
                break
            wait = min(waits) + random.uniform(0.05, 0.5)
            if wait > ctx.remaining_s() - 5:
                break
            await asyncio.sleep(wait)

        if budget_error is not None:
            raise budget_error
        if rate_limited:
            raise RateLimited(f"step {step!r}: every model is rate-limited ({last_error})",
                              retry_after=5)
        raise UpstreamError(f"step {step!r}: all models failed; last error: {last_error}")

    async def _sleep(self, ctx: RequestContext, seconds: float) -> None:
        await asyncio.sleep(max(0.0, min(seconds, ctx.remaining_s() - 0.5)))
