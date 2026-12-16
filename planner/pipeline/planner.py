"""The pipeline:  analyze (model) -> retrieve (BM25) -> draft (model)
-> check citations (deterministic) -> verify (model, optional) -> response."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path

from planner.config import NONE_MODEL, ModelsConfig, PipelineConfig, Selection
from planner.corpus.index import BM25Index
from planner.errors import BadModelOutput, NotReady, PlannerError
from planner.llm.providers import Message
from planner.llm.router import CallRecord, RequestContext, Router
from planner.pipeline import prompts
from planner.pipeline.jsonutil import extract_json
from planner.pipeline.retrieve import evidence_block, retrieve
from planner.pipeline.schemas import (Citation, DocumentUsed, NotAllowed, OpenQuestion, PlanResponse,
                                      PlanStep, StepModel, Usage)
from planner.pipeline.verify import Claim, check_citations, claims_for_verifier

STEPS = ("analyze", "draft", "verify")


class StepCache:
    """Memoises a step's output by (step, model, input). Used by optimize/eval so that
    combinations sharing a prefix (e.g. the same analyze model) do not pay twice.
    Cost and latency of the original call are kept and attributed on a hit. With a `path`
    every entry is appended to disk, so an interrupted search resumes without paying again."""

    def __init__(self, path: Path | None = None):
        self._d: dict[str, tuple[object, list[CallRecord]]] = {}
        self.path = path
        if path and path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    e = json.loads(line)
                    self._d[e["key"]] = (e["parsed"], [CallRecord(**c) for c in e["calls"]])
                except (ValueError, KeyError, TypeError):
                    continue  # a line cut off by the interruption
        self.hits = 0
        self._locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    def key(step: str, model: str, payload: str) -> str:
        return hashlib.sha256(f"{step}\x00{model}\x00{payload}".encode()).hexdigest()

    def lock(self, k: str) -> asyncio.Lock:
        return self._locks.setdefault(k, asyncio.Lock())

    def get(self, k):
        v = self._d.get(k)
        if v is not None:
            self.hits += 1
        return v

    def put(self, k, parsed, calls):
        self._d[k] = (parsed, calls)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"key": k, "parsed": parsed, "calls": [asdict(c) for c in calls]}) + "\n")


@dataclass
class _Run:
    ctx: RequestContext
    selection: Selection
    cache: StepCache | None
    attributed: list[CallRecord]  # cached calls: not charged now, but part of an answer's cost


class Planner:
    def __init__(self, models: ModelsConfig, pipeline: PipelineConfig, selection: Selection,
                 index: BM25Index, router: Router, response_cache_size: int = 0):
        self.models = models
        self.pipeline = pipeline
        self.selection = selection
        self.index = index
        self.router = router
        self._resp_cache: OrderedDict[str, PlanResponse] = OrderedDict()
        self._resp_cache_size = response_cache_size

    def chain(self, selection: Selection, step: str) -> list[str] | None:
        s = selection.steps[step]
        if s.model == NONE_MODEL:
            return None
        return [s.model] + [m for m in s.fallbacks if m != s.model and m != NONE_MODEL]

    # ------------------------------------------------------------------ main entry

    async def plan(self, scenario: str, max_cost_usd: float | None, *, selection: Selection | None = None,
                   step_cache: StepCache | None = None, fallbacks: bool = True,
                   deadline_s: float | None = None) -> PlanResponse:
        if not self.index.chunks:
            raise NotReady("no documents are indexed: put the SEBI/NSE documents (or the zip) in "
                           "data/raw and run `planner ingest`")
        sel = selection or self.selection
        if not fallbacks:
            sel = Selection(steps={k: v.model_copy(update={"fallbacks": []}) for k, v in sel.steps.items()})
        ck = self._cache_key(scenario, sel)
        if self._resp_cache_size and ck in self._resp_cache:
            self._resp_cache.move_to_end(ck)
            hit = self._resp_cache[ck].model_copy(deep=True)
            hit.usage = hit.usage.model_copy(update={"cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0,
                                                     "latency_ms": 0, "cached": True})
            return hit

        t0 = time.perf_counter()
        run = _Run(self.router.new_context(max_cost_usd, deadline_s), sel, step_cache, [])
        try:
            resp = await self._run(scenario, run, t0)
        except PlannerError as e:
            e.cost_usd = round(sum(c.cost_usd for c in run.ctx.calls), 8)  # spent before failing
            raise
        if self._resp_cache_size:
            self._resp_cache[ck] = resp.model_copy(deep=True)
            while len(self._resp_cache) > self._resp_cache_size:
                self._resp_cache.popitem(last=False)
        return resp

    async def _run(self, scenario: str, run: _Run, t0: float) -> PlanResponse:
        sel = run.selection

        analysis = await self._step(run, "analyze", [
            Message("system", prompts.ANALYZE_SYSTEM), Message("user", prompts.analyze_user(scenario))])
        queries = [q for q in analysis.get("search_queries", []) if isinstance(q, str)]
        queries += [q for q in analysis.get("issues", []) if isinstance(q, str)][:4]
        evidence = retrieve(self.index, scenario, queries, self.pipeline.retrieval)

        draft = await self._step(run, "draft", [
            Message("system", prompts.DRAFT_SYSTEM),
            Message("user", prompts.draft_user(scenario, analysis, evidence_block(self.index, evidence)))])

        claims, warnings = check_citations(draft, evidence, self.index)
        open_qs = _open_questions(draft)

        if self.chain(sel, "verify") is not None:
            block, ids = claims_for_verifier(claims, evidence)
            if ids:
                verdicts = await self._step(run, "verify", [
                    Message("system", prompts.VERIFY_SYSTEM), Message("user", prompts.verify_user(block))])
                for v in verdicts.get("verdicts") or []:
                    if not isinstance(v, dict):
                        continue
                    cl = ids.get(str(v.get("id", "")).strip())
                    if cl and str(v.get("verdict", "")).lower().startswith("no"):
                        cl.citations = []
                        warnings.append(f"verifier: citations do not support \"{cl.text[:60]}\" "
                                        f"({str(v.get('reason', ''))[:100]})")

        return self._assemble(claims, open_qs, draft, evidence, warnings, run, t0)

    # ------------------------------------------------------------------ steps

    async def _step(self, run: _Run, step: str, messages: list[Message]) -> dict:
        chain = self.chain(run.selection, step)
        cfg = self.pipeline.steps[step]

        async def call():
            _, parsed = await self.router.complete(
                run.ctx, step, chain, messages, max_tokens=cfg.max_tokens, temperature=cfg.temperature,
                json_output=True, parse=lambda t: _validated(step, extract_json(t)))
            return parsed

        if run.cache is None:
            return await call()
        key = StepCache.key(step, chain[0], json.dumps([m.content for m in messages]))
        async with run.cache.lock(key):
            hit = run.cache.get(key)
            if hit is not None:
                parsed, calls = hit
                run.attributed.extend(calls)
                return parsed
            n_before = len(run.ctx.calls)
            parsed = await call()
            run.cache.put(key, parsed, [c for c in run.ctx.calls[n_before:]])
            return parsed

    # ------------------------------------------------------------------ output

    def _assemble(self, claims: list[Claim], open_qs, draft: dict, evidence, warnings, run: _Run,
                  t0: float) -> PlanResponse:
        plan, not_allowed = [], []
        for cl in claims:
            cits = [Citation(document=c.document, page=c.page, quote=c.quote) for c in cl.citations]
            if cl.kind == "plan":
                if cits:
                    plan.append(PlanStep(step=cl.text, why=cl.detail, citations=cits))
                else:
                    warnings.append(f"removed unsupported plan step: \"{cl.text[:80]}\"")
            else:
                if cits:
                    not_allowed.append(NotAllowed(what=cl.text, alternative=cl.detail, citations=cits))
                else:
                    open_qs.append(OpenQuestion(
                        question=f"Is this permitted: {cl.text}?",
                        why_unclear="The drafter considered it not allowed, but no retrieved passage "
                                    "could be verified to say so."))

        cited_docs = {c.document for p in plan for c in p.citations} | \
                     {c.document for n in not_allowed for c in n.citations}
        labels = {e.label: e.chunk.doc_id for e in evidence}
        conflict_notes: dict[str, str] = {}
        for cf in draft.get("conflicts") or []:
            if isinstance(cf, dict) and labels.get(str(cf.get("relied_on"))):
                over = labels.get(str(cf.get("over")), "an earlier document")
                conflict_notes[labels[str(cf["relied_on"])]] = (
                    f"relied on over {over}: {str(cf.get('reason', ''))[:200]}")
        docs_used = []
        for d in sorted(cited_docs):
            m = self.index.docs.get(d)
            note = conflict_notes.get(d)
            if m and m.status != "in_force":
                newer = ", ".join(m.superseded_by or m.amended_by)
                note = (note + "; " if note else "") + f"{m.status} by {newer}"
            docs_used.append(DocumentUsed(document=d, issuer=m.issuer if m else None,
                                          date=m.date if m else None,
                                          status=m.status if m else "in_force", note=note))

        all_calls = run.ctx.calls + run.attributed
        ok = [c for c in all_calls if c.ok]
        models_used = []
        for step in STEPS:
            used = [c.model for c in ok if c.step == step]
            if used:
                mine = [c for c in all_calls if c.step == step]
                models_used.append(StepModel(step=step, model=used[-1],
                                             input_tokens=sum(c.input_tokens for c in mine),
                                             output_tokens=sum(c.output_tokens for c in mine),
                                             cost_usd=round(sum(c.cost_usd for c in mine), 8)))
        latency = (time.perf_counter() - t0) * 1000 + sum(c.latency_ms for c in run.attributed)
        usage = Usage(cost_usd=round(sum(c.cost_usd for c in all_calls), 8),
                      input_tokens=sum(c.input_tokens for c in all_calls),
                      output_tokens=sum(c.output_tokens for c in all_calls),
                      latency_ms=int(latency), models=models_used)
        return PlanResponse(plan=plan, not_allowed=not_allowed, open_questions=open_qs,
                            documents_relied_on=docs_used, warnings=warnings, usage=usage)

    def _cache_key(self, scenario: str, sel: Selection) -> str:
        norm = " ".join(scenario.lower().split())
        return hashlib.sha256((norm + sel.model_dump_json()).encode()).hexdigest()


def _validated(step: str, out: dict) -> dict:
    """Valid JSON of the wrong shape is a failed call (retried, then next model), not an
    empty 200 answer."""
    if step == "analyze" and not any(isinstance(q, str) and q.strip() for q in out.get("search_queries") or []):
        raise BadModelOutput(step, "no search_queries")
    if step == "draft" and not any(isinstance(out.get(k), list) and out[k]
                                   for k in ("plan", "not_allowed", "open_questions")):
        raise BadModelOutput(step, "empty answer")
    if step == "verify" and not isinstance(out.get("verdicts"), list):
        raise BadModelOutput(step, "no verdicts")
    return out


def _open_questions(draft: dict) -> list[OpenQuestion]:
    out = []
    for q in draft.get("open_questions") or []:
        if isinstance(q, dict) and q.get("question"):
            out.append(OpenQuestion(question=str(q["question"]), why_unclear=str(q.get("why_unclear") or "")))
        elif isinstance(q, str) and q.strip():
            out.append(OpenQuestion(question=q.strip(), why_unclear=""))
    return out
