# compliance-planner-client

```bash
pip install ./client
```

```python
from compliance_planner_client import PlannerClient, BudgetExceededError

with PlannerClient("http://localhost:8000") as client:
    try:
        res = client.plan("A research analyst wants to sell a black-box strategy ...", max_cost_usd=0.05)
    except BudgetExceededError as e:
        print("too expensive:", e.message)
    else:
        for step in res.plan:
            print(step.step, [(c.document, c.page) for c in step.citations])
        print(res.usage.cost_usd)
```

Async: `AsyncPlannerClient` has the same methods, awaited.

Exceptions (all subclass `PlannerError`, with `.status`, `.type`, `.message`):
`InvalidRequestError` (400), `BudgetExceededError` (402, this request's cap),
`BudgetExhaustedError` (503, service budget), `RateLimitedError` (429),
`PlannerTimeoutError` (504 or client-side timeout), `ServerError` (other 5xx),
`PlannerConnectionError` (service unreachable).

Retries: 429, 502, 503 (except `budget_exhausted`), 504, timeouts and connection
errors are retried with exponential backoff and jitter, honouring `Retry-After`
(`max_retries=3` by default). Budget and validation errors are never retried.
