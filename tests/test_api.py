"""End-to-end through the HTTP API, against the fake provider."""
import asyncio

import httpx
import pytest

from planner.api.app import create_app
from planner.config import Selection, StepSelection
from planner.llm.budget import BudgetLedger
from planner.service import build_components
from tests.conftest import settings_for

SCENARIO = "A stockbroker wants to let retail clients run their own algos through its API. What must it do?"


def client_for(components):
    app = create_app(components)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://svc")


async def test_plan_shape(components):
    async with client_for(components) as cl:
        r = await cl.post("/v1/plan", json={"scenario": SCENARIO})
    assert r.status_code == 200, r.text
    j = r.json()
    assert set(j) >= {"plan", "not_allowed", "open_questions", "usage"}
    assert j["plan"], "fake-good drafter should produce cited steps"
    for step in j["plan"]:
        assert step["citations"]
        for c in step["citations"]:
            assert c["document"].endswith((".pdf", ".docx")) and c["page"] >= 1 and c["quote"]
    u = j["usage"]
    assert u["cost_usd"] > 0 and u["input_tokens"] > 0 and u["latency_ms"] >= 0
    assert {m["step"] for m in u["models"]} >= {"analyze", "draft"}


async def test_25_parallel_requests_totals_exact(components):
    async with client_for(components) as cl:
        rs = await asyncio.gather(*(cl.post("/v1/plan", json={"scenario": f"{SCENARIO} variant {i}"})
                                    for i in range(30)))
        usage = (await cl.get("/v1/usage")).json()
    assert all(r.status_code == 200 for r in rs), [r.text for r in rs if r.status_code != 200][:2]
    total = sum(r.json()["usage"]["cost_usd"] for r in rs)
    tin = sum(r.json()["usage"]["input_tokens"] for r in rs)
    assert usage["spent_usd"] == pytest.approx(total, rel=1e-6)
    assert usage["input_tokens"] == tin
    assert usage["reserved_usd"] == pytest.approx(0, abs=1e-9)
    for mid, v in usage["per_model_peak_window"].items():
        assert v["requests"] <= v["rpm_limit"] and v["tokens"] <= v["tpm_limit"]


async def test_validation_error_shape(components):
    async with client_for(components) as cl:
        r = await cl.post("/v1/plan", json={"scenario": "short"})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request"


async def test_request_cap_402(components):
    async with client_for(components) as cl:
        r = await cl.post("/v1/plan", json={"scenario": SCENARIO, "max_cost_usd": 0.000001})
    assert r.status_code == 402
    assert r.json()["error"]["type"] == "request_budget_exceeded"


async def test_total_budget_503_and_never_overspent(corpus, tmp_path, fake_transport):
    s = settings_for(corpus, tmp_path, total_budget_usd=0.0005)
    c = build_components(s, ledger=BudgetLedger(0.0005), transport=fake_transport, response_cache=False)
    async with client_for(c) as cl:
        rs = await asyncio.gather(*(cl.post("/v1/plan", json={"scenario": f"{SCENARIO} {i}"}) for i in range(40)))
    codes = {r.status_code for r in rs}
    assert 503 in codes
    assert any(r.json().get("error", {}).get("type") == "budget_exhausted" for r in rs)
    assert c.ledger.snapshot()["spent_usd"] <= 0.0005


async def test_fallback_when_primary_flaky(corpus, tmp_path, fake_transport, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL_RATE", "1.0")  # the flaky model always fails
    s = settings_for(corpus, tmp_path)
    sel = Selection(steps={st: StepSelection(model="fake-flaky", fallbacks=["fake-strong"])
                           for st in ("analyze", "draft", "verify")})
    c = build_components(s, ledger=BudgetLedger(10), transport=fake_transport, selection=sel, response_cache=False)
    async with client_for(c) as cl:
        r = await cl.post("/v1/plan", json={"scenario": SCENARIO})
    assert r.status_code == 200
    assert {m["model"] for m in r.json()["usage"]["models"]} == {"fake-strong"}


async def test_all_models_down_is_502(corpus, tmp_path, fake_transport, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL_RATE", "1.0")
    s = settings_for(corpus, tmp_path)
    sel = Selection(steps={st: StepSelection(model="fake-flaky") for st in ("analyze", "draft", "verify")})
    c = build_components(s, ledger=BudgetLedger(10), transport=fake_transport, selection=sel, response_cache=False)
    c.router.cfg.backoff_base_s = 0.01
    async with client_for(c) as cl:
        r = await cl.post("/v1/plan", json={"scenario": SCENARIO})
    assert r.status_code == 502 and r.json()["error"]["type"] == "upstream_error"


async def test_response_cache(corpus, tmp_path, fake_transport):
    s = settings_for(corpus, tmp_path, response_cache_size=10)
    c = build_components(s, ledger=BudgetLedger(10), transport=fake_transport)
    async with client_for(c) as cl:
        a = (await cl.post("/v1/plan", json={"scenario": SCENARIO})).json()
        b = (await cl.post("/v1/plan", json={"scenario": SCENARIO.upper()})).json()
    assert b["usage"]["cached"] and b["usage"]["cost_usd"] == 0
    assert a["plan"] == b["plan"]
