"""Run the eval set through the pipeline and aggregate metrics."""
from __future__ import annotations

import asyncio
import csv
import json
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from planner.config import Selection
from planner.errors import BudgetExhausted, PlannerError
from planner.llm.providers import Message
from planner.pipeline import prompts
from planner.pipeline.jsonutil import extract_json
from planner.pipeline.planner import StepCache
from planner.evaluation.scoring import AnswerScore, deterministic_claim_checks, score_answer
from planner.service import Components


def load_scenarios(path: Path) -> list[dict]:
    out = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise ValueError(f"{path}:{n}: {e}") from e
    return out


@dataclass
class ScenarioResult:
    id: str
    category: str
    score: AnswerScore | None
    cost_usd: float
    latency_ms: float
    error: str | None = None
    answer: dict | None = None


@dataclass
class EvalSummary:
    n: int
    quality: float
    accuracy: float
    citation_recall: float
    hallucination_rate: float
    claims: int
    cost_per_answer_usd: float
    p50_latency_ms: float
    p95_latency_ms: float
    errors: int
    budget_exhausted: bool = False
    results: list[ScenarioResult] = field(default_factory=list)

    def row(self) -> dict:
        return {"n": self.n, "quality": round(self.quality, 4), "accuracy": round(self.accuracy, 4),
                "citation_recall": round(self.citation_recall, 4),
                "hallucination_rate": round(self.hallucination_rate, 4), "claims": self.claims,
                "cost_per_answer_usd": round(self.cost_per_answer_usd, 6),
                "p50_latency_ms": round(self.p50_latency_ms), "p95_latency_ms": round(self.p95_latency_ms),
                "errors": self.errors}


def _pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


async def judge_answer(c: Components, judge_model: str, answer: dict, cap: float | None) -> dict[int, bool]:
    """Ask a judge model whether each claim's (verified) quotes support it."""
    checks = deterministic_claim_checks(answer, c.index)
    lines, idx = [], {}
    for i, (_item, claim, good, chk) in enumerate(checks):
        if not chk.supported:
            continue
        cid = f"C{len(idx) + 1}"
        idx[cid] = i
        lines.append(f"[{cid}] claim: {claim[:500]}")
        for g in good:
            lines.append(f"    passage ({g['document']} p.{g['page']}): {g['quote']}")
    if not idx:
        return {}
    ctx = c.router.new_context(cap)
    _, parsed = await c.router.complete(
        ctx, "judge", [judge_model], [Message("system", prompts.VERIFY_SYSTEM),
                                      Message("user", prompts.verify_user("\n".join(lines)))],
        max_tokens=1500, parse=lambda t: extract_json(t))
    out = {}
    for v in parsed.get("verdicts") or []:
        if isinstance(v, dict) and str(v.get("id")) in idx:
            out[idx[str(v["id"])]] = not str(v.get("verdict", "")).lower().startswith("no")
    return out


async def run_eval(c: Components, scenarios: list[dict], *, selection: Selection | None = None,
                   step_cache: StepCache | None = None, fallbacks: bool = True, concurrency: int = 8,
                   judge_model: str | None = None, per_request_cap: float | None = None,
                   stop_event: asyncio.Event | None = None) -> EvalSummary:
    sem = asyncio.Semaphore(concurrency)

    async def one(scn: dict) -> ScenarioResult:
        async with sem:
            if stop_event and stop_event.is_set():
                return ScenarioResult(scn["id"], scn.get("category", ""), None, 0, 0, "skipped: budget")
            t0 = time.perf_counter()
            try:
                resp = await c.planner.plan(scn["scenario"], per_request_cap, selection=selection,
                                            step_cache=step_cache, fallbacks=fallbacks)
            except BudgetExhausted as e:
                if stop_event:
                    stop_event.set()
                return ScenarioResult(scn["id"], scn.get("category", ""), None, 0,
                                      (time.perf_counter() - t0) * 1000, f"budget_exhausted: {e.message}")
            except PlannerError as e:
                return ScenarioResult(scn["id"], scn.get("category", ""), None, 0,
                                      (time.perf_counter() - t0) * 1000, f"{e.type}: {e.message}")
            answer = resp.model_dump()
            verdicts = None
            if judge_model:
                try:
                    verdicts = await judge_answer(c, judge_model, answer, None)
                except BudgetExhausted:
                    if stop_event:
                        stop_event.set()
                except PlannerError:
                    verdicts = None  # fall back to lexical support for this answer
            sc = score_answer(scn, answer, c.index, verdicts)
            return ScenarioResult(scn["id"], scn.get("category", ""), sc, resp.usage.cost_usd,
                                  resp.usage.latency_ms, None, answer)

    results = await asyncio.gather(*(one(s) for s in scenarios))
    return summarize(results)


def summarize(results: list[ScenarioResult]) -> EvalSummary:
    ok = [r for r in results if r.score is not None]
    n = len(results)
    claims = sum(len(r.score.claims) for r in ok)
    unsupported = sum(r.score.unsupported for r in ok)
    # a failed answer counts as quality 0
    qual = sum(r.score.quality for r in ok) / n if n else 0.0
    return EvalSummary(
        n=n, quality=qual,
        accuracy=sum(r.score.accuracy for r in ok) / n if n else 0.0,
        citation_recall=sum(r.score.citation_recall for r in ok) / n if n else 0.0,
        hallucination_rate=unsupported / claims if claims else 0.0,
        claims=claims,
        cost_per_answer_usd=statistics.fmean([r.cost_usd for r in ok]) if ok else 0.0,
        p50_latency_ms=_pct([r.latency_ms for r in ok], 0.5),
        p95_latency_ms=_pct([r.latency_ms for r in ok], 0.95),
        errors=n - len(ok),
        budget_exhausted=any(r.error and r.error.startswith("budget_exhausted") for r in results),
        results=list(results))


def write_reports(summary: EvalSummary, out_dir: Path, name: str = "eval") -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / f"{name}.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "category", "quality", "accuracy", "citation_recall", "claims", "unsupported",
                    "hallucination_rate", "cost_usd", "latency_ms", "missed_key_points", "missed_citations",
                    "unresolved_key_points", "error"])
        for r in summary.results:
            s = r.score
            w.writerow([r.id, r.category,
                        round(s.quality, 4) if s else 0, round(s.accuracy, 4) if s else 0,
                        round(s.citation_recall, 4) if s else 0, len(s.claims) if s else 0,
                        s.unsupported if s else 0, round(s.hallucination_rate, 4) if s else "",
                        round(r.cost_usd, 6), round(r.latency_ms),
                        ";".join(s.missed_key_points) if s else "", ";".join(s.missed_citations) if s else "",
                        ";".join(s.unresolved_docs) if s else "", r.error or ""])
    (out_dir / f"{name}_summary.json").write_text(json.dumps(summary.row(), indent=2))
    with open(out_dir / f"{name}_answers.jsonl", "w") as f:
        for r in summary.results:
            f.write(json.dumps({"id": r.id, "error": r.error, "answer": r.answer,
                                "unsupported_claims": [c.__dict__ for c in (r.score.claims if r.score else [])
                                                       if not c.supported]}) + "\n")
