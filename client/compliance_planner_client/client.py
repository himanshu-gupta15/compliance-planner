"""Sync and async clients with retries."""
from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Optional

import httpx

from compliance_planner_client.errors import (PlannerConnectionError, PlannerError, PlannerTimeoutError,
                                              from_response)
from compliance_planner_client.models import PlanRequest, PlanResponse

DEFAULT_TIMEOUT = 200.0  # the service's own request deadline is 180 s


def _retry_after(resp: httpx.Response) -> Optional[float]:
    v = resp.headers.get("retry-after")
    try:
        return float(v) if v else None
    except ValueError:
        return None


def _parse(resp: httpx.Response) -> dict:
    try:
        body = resp.json()
    except ValueError:
        body = {"error": {"type": "invalid_response", "message": resp.text[:200]}}
    if resp.status_code >= 400:
        raise from_response(resp.status_code, body, _retry_after(resp))
    return body


class _Base:
    def __init__(self, base_url: str, *, timeout: float, max_retries: int, backoff_s: float,
                 max_backoff_s: float, headers: Optional[dict]):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self.max_backoff_s = max_backoff_s
        self.headers = {"user-agent": "compliance-planner-client/0.1", **(headers or {})}

    def _delay(self, attempt: int, err: PlannerError) -> float:
        if err.retry_after is not None:
            return min(err.retry_after, self.max_backoff_s)
        return min(self.max_backoff_s, self.backoff_s * 2 ** attempt) * random.uniform(0.5, 1.0)

    @staticmethod
    def _body(scenario: str, max_cost_usd: Optional[float]) -> dict:
        return PlanRequest(scenario=scenario, max_cost_usd=max_cost_usd).model_dump(exclude_none=True)


class PlannerClient(_Base):
    """Blocking client.

    >>> with PlannerClient("http://localhost:8000") as c:
    ...     res = c.plan("A broker wants to ...")
    """

    def __init__(self, base_url: str = "http://localhost:8000", *, timeout: float = DEFAULT_TIMEOUT,
                 max_retries: int = 3, backoff_s: float = 0.5, max_backoff_s: float = 10.0,
                 headers: Optional[dict] = None, transport: Optional[httpx.BaseTransport] = None):
        super().__init__(base_url, timeout=timeout, max_retries=max_retries, backoff_s=backoff_s,
                         max_backoff_s=max_backoff_s, headers=headers)
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout, headers=self.headers,
                                  transport=transport)

    def plan(self, scenario: str, max_cost_usd: Optional[float] = None) -> PlanResponse:
        return PlanResponse.model_validate(self._request("POST", "/v1/plan", self._body(scenario, max_cost_usd)))

    def health(self) -> dict:
        return self._request("GET", "/healthz")

    def usage(self) -> dict:
        return self._request("GET", "/v1/usage")

    def _request(self, method: str, path: str, json: Any = None) -> dict:
        attempt = 0
        while True:
            try:
                resp = self._http.request(method, path, json=json)
                return _parse(resp)
            except httpx.TimeoutException as e:
                err: PlannerError = PlannerTimeoutError(f"no response within {self.timeout}s")
                err.__cause__ = e
            except httpx.TransportError as e:
                err = PlannerConnectionError(f"cannot reach {self.base_url}: {e}")
                err.__cause__ = e
            except PlannerError as e:
                err = e
            if not err.retryable or attempt >= self.max_retries:
                raise err
            time.sleep(self._delay(attempt, err))
            attempt += 1

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "PlannerClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class AsyncPlannerClient(_Base):
    """asyncio client; same methods as PlannerClient, awaited."""

    def __init__(self, base_url: str = "http://localhost:8000", *, timeout: float = DEFAULT_TIMEOUT,
                 max_retries: int = 3, backoff_s: float = 0.5, max_backoff_s: float = 10.0,
                 headers: Optional[dict] = None, transport: Optional[httpx.AsyncBaseTransport] = None):
        super().__init__(base_url, timeout=timeout, max_retries=max_retries, backoff_s=backoff_s,
                         max_backoff_s=max_backoff_s, headers=headers)
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=timeout, headers=self.headers,
                                       transport=transport)

    async def plan(self, scenario: str, max_cost_usd: Optional[float] = None) -> PlanResponse:
        body = await self._request("POST", "/v1/plan", self._body(scenario, max_cost_usd))
        return PlanResponse.model_validate(body)

    async def health(self) -> dict:
        return await self._request("GET", "/healthz")

    async def usage(self) -> dict:
        return await self._request("GET", "/v1/usage")

    async def _request(self, method: str, path: str, json: Any = None) -> dict:
        attempt = 0
        while True:
            try:
                resp = await self._http.request(method, path, json=json)
                return _parse(resp)
            except httpx.TimeoutException as e:
                err: PlannerError = PlannerTimeoutError(f"no response within {self.timeout}s")
                err.__cause__ = e
            except httpx.TransportError as e:
                err = PlannerConnectionError(f"cannot reach {self.base_url}: {e}")
                err.__cause__ = e
            except PlannerError as e:
                err = e
            if not err.retryable or attempt >= self.max_retries:
                raise err
            await asyncio.sleep(self._delay(attempt, err))
            attempt += 1

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "AsyncPlannerClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()
