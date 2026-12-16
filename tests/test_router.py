"""Retries, fallback, timeouts and budget refusal, against scripted providers."""
import json

import httpx
import pytest

from planner.config import ModelsConfig, RouterConfig
from planner.errors import RateLimited, RequestBudgetExceeded, UpstreamError
from planner.llm.budget import BudgetLedger
from planner.llm.providers import Message
from planner.llm.router import Router
from planner.pipeline.jsonutil import extract_json


def models(*names, api="openai"):
    return ModelsConfig.model_validate({"models": [
        {"id": n, "api": api, "base_url": f"http://{n}.test/v1", "model": n, "timeout_s": 0.3,
         "price_per_million_tokens": {"input": 1.0, "output": 2.0},
         "limits": {"requests_per_minute": 1000, "tokens_per_minute": 10**7}} for n in names]})


def ok_body(text='{"ok": true}', api="openai"):
    if api == "openai":
        return {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
    return {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 100, "output_tokens": 50}}


class Script:
    """Per-host list of responses ('ok', 500, 429, 401, 'timeout', 'garbage')."""

    def __init__(self, plan: dict[str, list], api="openai"):
        self.plan = {k: list(v) for k, v in plan.items()}
        self.calls: list[str] = []
        self.api = api

    def __call__(self, request: httpx.Request):
        host = request.url.host.split(".")[0]
        self.calls.append(host)
        step = self.plan[host].pop(0) if len(self.plan[host]) > 1 else self.plan[host][0]
        if step == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if step == "garbage":
            return httpx.Response(200, json=ok_body("not json at all", self.api))
        if step == "ok":
            return httpx.Response(200, json=ok_body(api=self.api))
        return httpx.Response(step, json={"error": "x"}, headers={"retry-after": "0"})


def router(cfg_models, script, **kw):
    cfg = RouterConfig(max_retries=2, backoff_base_s=0.01, backoff_max_s=0.02, circuit_failures=100, **kw)
    return Router(cfg_models, cfg, BudgetLedger(100), transport=httpx.MockTransport(script))


async def call(r: Router, chain, cap=None):
    ctx = r.new_context(cap)
    comp, parsed = await r.complete(ctx, "draft", chain, [Message("system", "s"), Message("user", "u")],
                                    max_tokens=200, parse=lambda t: extract_json(t))
    return ctx, comp, parsed


async def test_retry_then_success():
    s = Script({"a": [500, 500, "ok"]})
    r = router(models("a"), s)
    ctx, comp, parsed = await call(r, ["a"])
    assert parsed == {"ok": True} and s.calls == ["a", "a", "a"]
    assert ctx.budget.spent_usd == pytest.approx((100 * 1 + 50 * 2) / 1e6)


async def test_fallback_on_persistent_errors():
    s = Script({"a": [503], "b": ["ok"]})
    r = router(models("a", "b"), s)
    ctx, comp, _ = await call(r, ["a", "b"])
    assert comp.model_id == "b"
    assert s.calls == ["a", "a", "a", "b"]
    assert ctx.budget.spent_usd == pytest.approx(0.0002)  # failed calls were not billed


async def test_fatal_error_falls_back_without_retry():
    s = Script({"a": [401], "b": ["ok"]})
    r = router(models("a", "b"), s)
    _, comp, _ = await call(r, ["a", "b"])
    assert s.calls == ["a", "b"] and comp.model_id == "b"


async def test_rate_limit_falls_back():
    s = Script({"a": [429], "b": ["ok"]})
    r = router(models("a", "b"), s)
    _, comp, _ = await call(r, ["a", "b"])
    assert comp.model_id == "b"


async def test_all_rate_limited_raises_rate_limited():
    s = Script({"a": [429]})
    r = router(models("a"), s)
    with pytest.raises(RateLimited):
        await call(r, ["a"])


async def test_timeout_falls_back_and_charges_worst_case():
    s = Script({"a": ["timeout"], "b": ["ok"]})
    r = router(models("a", "b"), s)
    ctx, comp, _ = await call(r, ["a", "b"])
    assert comp.model_id == "b"
    timeouts = [c for c in ctx.calls if c.error == "timeout"]
    assert len(timeouts) == 3 and all(c.cost_usd > 0 for c in timeouts)


async def test_bad_json_falls_back():
    s = Script({"a": ["garbage"], "b": ["ok"]})
    r = router(models("a", "b"), s)
    _, comp, parsed = await call(r, ["a", "b"])
    assert comp.model_id == "b" and parsed == {"ok": True}


async def test_all_fail_is_upstream_error():
    s = Script({"a": [500], "b": [502]})
    r = router(models("a", "b"), s)
    with pytest.raises(UpstreamError):
        await call(r, ["a", "b"])


async def test_request_cap_refuses_before_calling():
    s = Script({"a": ["ok"]})
    r = router(models("a"), s)
    with pytest.raises(RequestBudgetExceeded):
        await call(r, ["a"], cap=0.0000001)
    assert s.calls == []  # nothing was sent, nothing spent
    assert r.ledger.snapshot()["spent_usd"] == 0


async def test_anthropic_protocol():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        seen["key"] = req.headers.get("x-api-key")
        return httpx.Response(200, json=ok_body(api="anthropic"))

    import os
    os.environ["TEST_ANTHROPIC_KEY"] = "sk-test"
    cfg = ModelsConfig.model_validate({"models": [
        {"id": "c", "api": "anthropic", "base_url": "https://api.example.com/v1", "api_key_env": "TEST_ANTHROPIC_KEY",
         "model": "claude-x", "price_per_million_tokens": {"input": 1, "output": 1},
         "limits": {"requests_per_minute": 10, "tokens_per_minute": 100000}}]})
    r = Router(cfg, RouterConfig(), BudgetLedger(1), transport=httpx.MockTransport(handler))
    _, comp, parsed = await call(r, ["c"])
    assert seen["url"] == "https://api.example.com/v1/messages"
    assert seen["body"]["system"] == "s" and seen["body"]["messages"] == [{"role": "user", "content": "u"}]
    assert seen["key"] == "sk-test"
    assert comp.input_tokens == 100 and parsed == {"ok": True}


async def test_missing_key_model_is_skipped():
    import os
    os.environ.pop("NOPE_KEY", None)
    cfg = ModelsConfig.model_validate({"models": [
        {"id": "nokey", "api": "openai", "base_url": "http://nokey.test/v1", "api_key_env": "NOPE_KEY", "model": "x",
         "price_per_million_tokens": {"input": 1, "output": 1},
         "limits": {"requests_per_minute": 10, "tokens_per_minute": 100000}},
        {"id": "b", "api": "openai", "base_url": "http://b.test/v1", "model": "x",
         "price_per_million_tokens": {"input": 1, "output": 1},
         "limits": {"requests_per_minute": 10, "tokens_per_minute": 100000}}]})
    s = Script({"b": ["ok"]})
    r = Router(cfg, RouterConfig(), BudgetLedger(1), transport=httpx.MockTransport(s))
    _, comp, _ = await call(r, ["nokey", "b"])
    assert comp.model_id == "b"


async def test_adapts_to_models_that_reject_parameters():
    bodies = []

    def handler(req: httpx.Request):
        b = json.loads(req.content)
        bodies.append(b)
        if "max_tokens" in b:
            return httpx.Response(400, json={"error": "Use 'max_completion_tokens' instead of 'max_tokens'"})
        if "temperature" in b:
            return httpx.Response(400, json={"error": "temperature is not supported with this model"})
        return httpx.Response(200, json=ok_body())

    r = router(models("a"), handler)
    ctx, _, parsed = await call(r, ["a"])
    assert parsed == {"ok": True} and len(bodies) == 3
    assert "max_completion_tokens" in bodies[-1] and "temperature" not in bodies[-1]
    await call(r, ["a"])
    assert len(bodies) == 4  # learned: the next call works first time
    assert r.ledger.snapshot()["calls"] == 2


async def test_timeout_tokens_match_ledger():
    s = Script({"a": ["timeout"], "b": ["ok"]})
    r = router(models("a", "b"), s)
    ctx, _, _ = await call(r, ["a", "b"])
    snap = r.ledger.snapshot()
    assert sum(c.input_tokens for c in ctx.calls) == snap["input_tokens"]
    assert sum(c.output_tokens for c in ctx.calls) == snap["output_tokens"]
    assert sum(c.cost_usd for c in ctx.calls) == pytest.approx(snap["spent_usd"])


def test_empty_draft_is_a_failed_call():
    from planner.errors import BadModelOutput
    from planner.pipeline.planner import _validated

    with pytest.raises(BadModelOutput):
        _validated("draft", {})
    assert _validated("draft", {"plan": [], "open_questions": [{"question": "?"}]})


def test_hindi_is_not_underestimated():
    from planner.llm.budget import estimate_tokens

    assert estimate_tokens("नियम" * 100) >= 1000
