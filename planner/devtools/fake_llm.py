"""A fake model provider speaking both OpenAI Chat Completions and Anthropic
Messages, for tests, load tests and an offline demo. It is NOT a model: it
builds answers mechanically from the evidence in the prompt.

Behaviour is chosen by the requested model name:
  *good*       quotes evidence verbatim, covers many passages
  *mid*        covers only the first two passages
  *bad*        invents quotes (to exercise hallucination detection)
  *flaky*      fails with HTTP 500 on a share of calls (FAKE_FAIL_RATE, default 0.5)
  *ratelimit*  always answers HTTP 429
  *slow*       sleeps FAKE_SLOW_S seconds (default 30) to trigger timeouts
  *broken*     answers with text that is not JSON
Run:  uvicorn planner.devtools.fake_llm:app --port 9000
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="fake-llm")
_calls: dict[str, deque] = defaultdict(deque)
_peak_rpm: dict[str, int] = defaultdict(int)
_total: dict[str, int] = defaultdict(int)
_lock = asyncio.Lock()


def _tok(s: str) -> int:
    return max(1, len(s) // 4)


EVIDENCE_RE = re.compile(r"\[(E\d+)\] document: (.+?) \| page (\d+) \|[^\n]*\n(?:subject: [^\n]*\n)?(.*?)(?=\n\n\[E\d+\] document:|\n\nReturn the JSON now\.|\Z)", re.S)


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.;:])\s+", text.replace("\n", " "))
    return [p.strip() for p in parts if 40 <= len(p.strip()) <= 260]


def _analyze(user: str) -> dict:
    scen = user.split("SCENARIO:", 1)[-1]
    words = re.findall(r"[A-Za-z]{4,}", scen)
    queries = [" ".join(words[i:i + 5]) for i in range(0, min(len(words), 40), 5)]
    return {"entities": [], "activities": [scen.strip()[:100]], "issues": queries[:4], "search_queries": queries}


def _draft(user: str, quality: str) -> dict:
    ev = EVIDENCE_RE.findall(user)
    if quality == "mid":
        ev = ev[:2]
    elif quality == "good":
        ev = ev[:8]
    plan, not_allowed = [], []
    for label, _doc, _page, text in ev:
        sents = _sentences(text)
        if not sents:
            continue
        s = sents[0]
        quote = s if quality != "bad" else "The regulator permits all such arrangements without conditions."
        item = {"step": s[:160], "why": f"Required by the cited passage. {s}",
                "citations": [{"evidence": label, "quote": " ".join(quote.split()[:35])}]}
        forbid = [x for x in sents if re.search(r"shall not|not permitted|prohibit|not be allowed", x, re.I)]
        if forbid:
            not_allowed.append({"what": forbid[0][:160], "alternative": f"Follow the permitted route: {s[:120]}",
                                "citations": [{"evidence": label, "quote": " ".join(forbid[0].split()[:35])}]})
        plan.append(item)
    return {"plan": plan, "not_allowed": not_allowed,
            "open_questions": [{"question": "Which thresholds apply to this exact setup?",
                                "why_unclear": "The passages do not state a number for this case."}],
            "conflicts": []}


def _verify(user: str) -> dict:
    return {"verdicts": [{"id": cid, "verdict": "yes", "reason": "fake"} for cid in re.findall(r"\[(C\d+)\]", user)]}


async def _answer(model: str, system: str, user: str) -> tuple[int, dict | str]:
    now = time.monotonic()
    async with _lock:
        q = _calls[model]
        q.append(now)
        while q and q[0] <= now - 60:
            q.popleft()
        _peak_rpm[model] = max(_peak_rpm[model], len(q))
        _total[model] += 1
    await asyncio.sleep(float(os.environ.get("FAKE_LATENCY_MS", "30")) / 1000 * random.uniform(0.5, 1.5))
    if "ratelimit" in model:
        return 429, {"error": {"message": "rate limited (fake)"}}
    if "flaky" in model and random.random() < float(os.environ.get("FAKE_FAIL_RATE", "0.5")):
        return 500, {"error": {"message": "internal error (fake)"}}
    if "slow" in model:
        await asyncio.sleep(float(os.environ.get("FAKE_SLOW_S", "30")))
    if "broken" in model:
        return 200, "Sure! Here is my answer, but not in JSON."
    quality = "bad" if "bad" in model else ("mid" if "mid" in model else "good")
    if "[step:analyze]" in system:
        out = _analyze(user)
    elif "[step:draft]" in system:
        out = _draft(user, quality)
    else:
        out = _verify(user)
    return 200, json.dumps(out)


@app.post("/v1/chat/completions")
async def chat(req: Request):
    body = await req.json()
    msgs = body.get("messages", [])
    system = "\n".join(m["content"] for m in msgs if m["role"] == "system")
    user = "\n".join(m["content"] for m in msgs if m["role"] == "user")
    status, out = await _answer(body.get("model", ""), system, user)
    if status != 200:
        return JSONResponse(out, status_code=status, headers={"retry-after": "1"} if status == 429 else None)
    return {"id": "fake", "object": "chat.completion", "model": body.get("model"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": out}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": _tok(system + user), "completion_tokens": _tok(out)}}


@app.post("/v1/messages")
async def messages(req: Request):
    body = await req.json()
    system = body.get("system", "")
    user = "\n".join(m["content"] if isinstance(m["content"], str) else json.dumps(m["content"])
                     for m in body.get("messages", []) if m["role"] == "user")
    status, out = await _answer(body.get("model", ""), system, user)
    if status != 200:
        return JSONResponse({"type": "error", "error": out.get("error") if isinstance(out, dict) else out},
                            status_code=status)
    return {"id": "fake", "type": "message", "role": "assistant", "model": body.get("model"),
            "content": [{"type": "text", "text": out}], "stop_reason": "end_turn",
            "usage": {"input_tokens": _tok(system + user), "output_tokens": _tok(out)}}


@app.get("/stats")
async def stats():
    return {"peak_requests_per_60s": dict(_peak_rpm), "total_requests": dict(_total)}


@app.post("/reset")
async def reset():
    _calls.clear()
    _peak_rpm.clear()
    _total.clear()
    return {"ok": True}
