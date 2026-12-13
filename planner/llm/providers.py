"""Thin adapters for the two wire protocols we support.

- `openai`: OpenAI-compatible Chat Completions (OpenAI, Groq, Together, OpenRouter,
  vLLM, Ollama, LM Studio, Gemini's OpenAI endpoint, ...)
- `anthropic`: Anthropic Messages API

Plain httpx instead of vendor SDKs: one code path, explicit timeouts, and an
injectable transport so tests can run against a fake provider.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from planner.config import ModelSpec
from planner.errors import ProviderError, ProviderFatal, ProviderRateLimited, ProviderTimeout


@dataclass
class Message:
    role: str  # "system" | "user" | "assistant"
    content: str


@dataclass
class Completion:
    text: str
    input_tokens: int | None  # None if the provider did not report usage
    output_tokens: int | None
    latency_ms: float
    model_id: str


def _retry_after(resp: httpx.Response) -> float | None:
    for h in ("retry-after", "x-ratelimit-reset-requests"):
        v = resp.headers.get(h)
        if v:
            try:
                return max(0.0, float(v.rstrip("s")))
            except ValueError:
                pass
    return None


def _raise_for_status(spec: ModelSpec, resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    body = resp.text[:300]
    if resp.status_code == 429:
        raise ProviderRateLimited(spec.id, f"429 rate limited: {body}", status=429,
                                  retry_after=_retry_after(resp))
    if resp.status_code in (408, 409, 425) or resp.status_code >= 500:  # incl. Anthropic 529 overloaded
        raise ProviderError(spec.id, f"{resp.status_code}: {body}", status=resp.status_code,
                            retry_after=_retry_after(resp))
    raise ProviderFatal(spec.id, f"{resp.status_code}: {body}", status=resp.status_code)


class Provider:
    def __init__(self, spec: ModelSpec, http: httpx.AsyncClient):
        self.spec = spec
        self.http = http

    async def complete(self, messages: list[Message], *, max_tokens: int, temperature: float,
                       json_output: bool, timeout_s: float) -> Completion:
        url, headers, body = self._build(messages, max_tokens, temperature, json_output)
        t0 = time.perf_counter()
        try:
            resp = await self.http.post(url, headers=headers, json=body, timeout=timeout_s)
        except httpx.TimeoutException as e:
            raise ProviderTimeout(self.spec.id, f"timeout after {timeout_s}s") from e
        except httpx.TransportError as e:
            raise ProviderError(self.spec.id, f"transport error: {e!r}") from e
        latency = (time.perf_counter() - t0) * 1000
        _raise_for_status(self.spec, resp)
        try:
            data = resp.json()
        except ValueError as e:
            raise ProviderError(self.spec.id, f"non-JSON response: {resp.text[:200]}") from e
        text, tin, tout = self._parse(data)
        return Completion(text=text, input_tokens=tin, output_tokens=tout, latency_ms=latency,
                          model_id=self.spec.id)

    # -- per protocol -----------------------------------------------------------------

    def _build(self, messages, max_tokens, temperature, json_output):
        s = self.spec
        key = s.api_key
        if s.api == "openai":
            headers = {"content-type": "application/json", **s.extra_headers}
            if key:
                headers["authorization"] = f"Bearer {key}"
            body: dict = {
                "model": s.model,
                "messages": [{"role": m.role, "content": m.content} for m in messages],
                s.max_tokens_param: max_tokens,
            }
            if s.send_temperature:
                body["temperature"] = temperature
            if json_output and s.json_mode:
                body["response_format"] = {"type": "json_object"}
            body.update(s.extra_body)
            return f"{s.base_url}/chat/completions", headers, body

        headers = {"content-type": "application/json", "anthropic-version": "2023-06-01",
                   **s.extra_headers}
        if key:
            headers["x-api-key"] = key
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        body = {
            "model": s.model,
            "max_tokens": max_tokens,
            "messages": [{"role": m.role, "content": m.content} for m in messages
                         if m.role != "system"],
        }
        if system:
            body["system"] = system
        if s.send_temperature:
            body["temperature"] = temperature
        body.update(s.extra_body)
        path = "/messages" if s.base_url.endswith("/v1") else "/v1/messages"
        return f"{s.base_url}{path}", headers, body

    def _parse(self, data: dict) -> tuple[str, int | None, int | None]:
        if self.spec.api == "openai":
            try:
                text = data["choices"][0]["message"].get("content") or ""
            except (KeyError, IndexError, TypeError) as e:
                raise ProviderError(self.spec.id, f"unexpected response shape: {str(data)[:200]}") from e
            u = data.get("usage") or {}
            return text, u.get("prompt_tokens"), u.get("completion_tokens")
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        u = data.get("usage") or {}
        tin = u.get("input_tokens")
        if tin is not None:  # prompt caching splits input tokens across fields
            tin += (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
        return text, tin, u.get("output_tokens")
