"""Typed exceptions raised by the client."""
from __future__ import annotations

from typing import Optional


class PlannerError(Exception):
    """Base class. `status` is the HTTP status (None if no response), `type` the
    service's error.type."""

    retryable = False

    def __init__(self, message: str, *, status: Optional[int] = None, type: Optional[str] = None,
                 retry_after: Optional[float] = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.type = type
        self.retry_after = retry_after

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(status={self.status}, type={self.type!r}, message={self.message!r})"


class InvalidRequestError(PlannerError):
    """400: the request was malformed."""


class BudgetExceededError(PlannerError):
    """402: answering would cost more than this request's max_cost_usd (or the server cap)."""


class BudgetExhaustedError(PlannerError):
    """503 budget_exhausted: the service's total budget is used up. Not retried."""


class RateLimitedError(PlannerError):
    """429: the service or every model behind it is rate limited."""

    retryable = True


class PlannerTimeoutError(PlannerError):
    """504 from the service, or the client-side timeout fired."""

    retryable = True


class ServerError(PlannerError):
    """Other 5xx."""

    retryable = True


class PlannerConnectionError(PlannerError):
    """The service could not be reached."""

    retryable = True


def from_response(status: int, body: dict, retry_after: Optional[float]) -> PlannerError:
    err = (body or {}).get("error") or {}
    etype = err.get("type")
    msg = err.get("message") or f"HTTP {status}"
    kw = dict(status=status, type=etype, retry_after=retry_after)
    if status in (400, 422):
        return InvalidRequestError(msg, **kw)
    if status == 402:
        return BudgetExceededError(msg, **kw)
    if status == 429:
        return RateLimitedError(msg, **kw)
    if status == 504:
        return PlannerTimeoutError(msg, **kw)
    if status == 503 and etype == "budget_exhausted":
        return BudgetExhaustedError(msg, **kw)
    if status >= 500:
        e = ServerError(msg, **kw)
        e.retryable = status in (502, 503)
        return e
    return PlannerError(msg, **kw)
