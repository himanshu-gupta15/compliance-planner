"""Typed errors. Each maps to an HTTP status and an `error.type` in the API."""
from __future__ import annotations


class PlannerError(Exception):
    status = 500
    type = "internal_error"

    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after
        self.cost_usd: float | None = None  # money already spent on the failed request


class InvalidRequest(PlannerError):
    status = 400
    type = "invalid_request"


class RequestBudgetExceeded(PlannerError):
    """The next model call could cost more than what is left of this request's cap."""
    status = 402
    type = "request_budget_exceeded"


class BudgetExhausted(PlannerError):
    """The service's total budget would be crossed."""
    status = 503
    type = "budget_exhausted"


class RateLimited(PlannerError):
    status = 429
    type = "rate_limited"


class Overloaded(RateLimited):
    type = "overloaded"


class UpstreamError(PlannerError):
    """Every model in a step's fallback chain failed."""
    status = 502
    type = "upstream_error"


class DeadlineExceeded(PlannerError):
    status = 504
    type = "timeout"


class NotReady(PlannerError):
    status = 503
    type = "not_ready"


# --- provider-level errors (internal; the router turns them into the above) ---


class ProviderError(Exception):
    """A single model call failed."""

    retryable = True

    def __init__(self, model_id: str, message: str, *, status: int | None = None,
                 retry_after: float | None = None):
        super().__init__(f"[{model_id}] {message}")
        self.model_id = model_id
        self.status = status
        self.retry_after = retry_after


class ProviderRateLimited(ProviderError):
    pass


class ProviderTimeout(ProviderError):
    pass


class ProviderFatal(ProviderError):
    """Not worth retrying on this model (bad key, unknown model, bad request)."""

    retryable = False


class BadModelOutput(ProviderError):
    """The model answered but not with usable JSON."""

    retryable = True
