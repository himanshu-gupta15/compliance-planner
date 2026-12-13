import httpx
import pytest

from compliance_planner_client import (AsyncPlannerClient, BudgetExceededError, BudgetExhaustedError,
                                       InvalidRequestError, PlannerClient, PlannerConnectionError,
                                       PlannerTimeoutError, PlanResponse, RateLimitedError, ServerError)

OK = {
    "plan": [{"step": "Get the algo approved by the exchange", "why": "required",
              "citations": [{"document": "05_sebi.pdf", "page": 3, "quote": "shall obtain approval"}]}],
    "not_allowed": [{"what": "shared API key", "alternative": "per-client keys",
                     "citations": [{"document": "05_sebi.pdf", "page": 4, "quote": "unique API key"}]}],
    "open_questions": [{"question": "OPS threshold?", "why_unclear": "not stated"}],
    "usage": {"cost_usd": 0.01, "input_tokens": 100, "output_tokens": 50, "latency_ms": 900,
              "models": [{"step": "draft", "model": "m"}]},
    "some_future_field": 1,
}


def err(status, type_, retry_after=None):
    h = {"retry-after": str(retry_after)} if retry_after is not None else {}
    return httpx.Response(status, json={"error": {"type": type_, "message": "msg"}}, headers=h)


class Seq:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return r


def sync_client(seq, **kw):
    return PlannerClient("http://svc", transport=httpx.MockTransport(seq), backoff_s=0.001, **kw)


def test_plan_typed_response():
    seq = Seq(httpx.Response(200, json=OK))
    with sync_client(seq) as c:
        res = c.plan("A broker wants to offer algos", max_cost_usd=0.05)
    assert isinstance(res, PlanResponse)
    assert res.plan[0].citations[0].page == 3
    assert res.usage.models[0].model == "m"
    import json
    assert json.loads(seq.requests[0].content) == {"scenario": "A broker wants to offer algos", "max_cost_usd": 0.05}


def test_request_validated_client_side():
    with pytest.raises(Exception):
        sync_client(Seq(httpx.Response(200, json=OK))).plan("short")


@pytest.mark.parametrize("status,type_,exc", [
    (400, "invalid_request", InvalidRequestError),
    (402, "request_budget_exceeded", BudgetExceededError),
    (503, "budget_exhausted", BudgetExhaustedError),
])
def test_non_retryable_errors(status, type_, exc):
    seq = Seq(err(status, type_))
    with pytest.raises(exc) as ei:
        sync_client(seq).plan("A broker wants to offer algos")
    assert ei.value.status == status and ei.value.type == type_
    assert len(seq.requests) == 1


def test_retries_rate_limit_then_succeeds():
    seq = Seq(err(429, "rate_limited", retry_after=0), err(502, "upstream_error"), httpx.Response(200, json=OK))
    res = sync_client(seq).plan("A broker wants to offer algos")
    assert res.plan and len(seq.requests) == 3


def test_gives_up_after_max_retries():
    seq = Seq(err(429, "rate_limited", retry_after=0))
    with pytest.raises(RateLimitedError):
        sync_client(seq, max_retries=2).plan("A broker wants to offer algos")
    assert len(seq.requests) == 3


def test_server_500_not_retried_but_502_is():
    seq = Seq(err(500, "internal_error"))
    with pytest.raises(ServerError):
        sync_client(seq).plan("A broker wants to offer algos")
    assert len(seq.requests) == 1


def test_timeout_and_connection_errors():
    seq = Seq(httpx.ReadTimeout("t"))
    with pytest.raises(PlannerTimeoutError):
        sync_client(seq, max_retries=1).plan("A broker wants to offer algos")
    assert len(seq.requests) == 2
    seq = Seq(httpx.ConnectError("refused"))
    with pytest.raises(PlannerConnectionError):
        sync_client(seq, max_retries=0).plan("A broker wants to offer algos")


async def test_async_client():
    seq = Seq(err(503, "upstream_error"), httpx.Response(200, json=OK))
    async with AsyncPlannerClient("http://svc", transport=httpx.MockTransport(seq), backoff_s=0.001) as c:
        res = await c.plan("A broker wants to offer algos")
    assert res.not_allowed[0].alternative == "per-client keys"
    assert len(seq.requests) == 2


async def test_async_budget_error():
    seq = Seq(err(402, "request_budget_exceeded"))
    async with AsyncPlannerClient("http://svc", transport=httpx.MockTransport(seq)) as c:
        with pytest.raises(BudgetExceededError):
            await c.plan("A broker wants to offer algos", max_cost_usd=0.0001)
