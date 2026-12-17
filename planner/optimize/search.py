"""Choose a model for each pipeline step: the cheapest combination that meets a
quality bar on the eval set, without spending more than a budget to find it.

Search: greedy coordinate descent from the top, with screening.
 1. Start from the strongest combination (the most expensive model on every step)
    and evaluate it on the full set. This is the reference quality.
 2. Take the step that costs the most in the current combination. Try its cheaper
    models, cheapest first. Each candidate is first *screened* on a small
    stratified subset; only candidates that come close to the bar are evaluated
    on the full set. The first (cheapest) candidate that meets the bar on the full
    set replaces the current model for that step.
 3. Move to the next most expensive step; repeat the sweep once more if anything
    changed (steps interact: a better analyzer can make a cheaper drafter enough).
 4. Pick the cheapest fully evaluated combination that meets the bar.

This evaluates O(steps x models) combinations instead of models^steps.

Money:
 - A step cache keyed on (step, model, exact input) means combinations that share a
   prefix (same analyze model -> same retrieval -> same draft input) reuse earlier
   outputs instead of paying again. Their cost is still attributed to each answer,
   so cost-per-answer in the report is the real cost of running that combination.
 - Before each evaluation its cost is estimated from prices x observed tokens; a
   candidate that would not fit in the remaining budget is skipped.
 - Every model call reserves its worst-case cost on a ledger capped at
   --budget-usd, so the search can never overspend even if estimates are wrong.
   When the budget runs out the search stops and picks from what it has.
"""
from __future__ import annotations

import asyncio
import csv
import json
import statistics
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from planner.config import NONE_MODEL, Selection, StepSelection, save_selection
from planner.evaluation.runner import EvalSummary, run_eval
from planner.llm.budget import BudgetLedger
from planner.pipeline.planner import StepCache
from planner.service import Components, build_components

DEFAULT_TOKENS = {  # prior per-call token estimates, replaced by observations as the search runs
    "analyze": (700, 450),
    "draft": (8000, 2000),
    "verify": (3000, 500),
}
SCREEN_MARGIN = 0.10


@dataclass
class Tried:
    combo: dict[str, str]
    phase: str  # screen | full | skipped_budget
    summary: EvalSummary | None
    note: str = ""
    spend_so_far: float = 0.0


class Optimizer:
    def __init__(self, c: Components, scenarios: list[dict], min_quality: float, *, screen_n: int = 6,
                 concurrency: int = 8, judge_model: str | None = None, max_rounds: int = 2, screen_only: bool = False,
                 cache_path: Path | None = None, log=print):
        self.c = c
        self.scenarios = scenarios
        self.min_quality = min_quality
        self.screen = stratified(scenarios, screen_n)
        self.concurrency = concurrency
        self.judge = judge_model
        self.max_rounds = max_rounds
        self.screen_only = screen_only
        self.log = log
        self.cache = StepCache(cache_path)
        self.tried: list[Tried] = []
        self._results: dict[tuple, EvalSummary] = {}
        self.stop = asyncio.Event()
        self.tok_obs: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
        self.steps = list(c.pipeline.steps)
        avail = c.models.available()
        if not avail:
            raise RuntimeError("no configured model is available (set the API key env vars)")
        self.options: dict[str, list[str]] = {}
        for s in self.steps:
            opts = [m.id for m in avail]
            if c.pipeline.steps[s].optional:
                opts.append(NONE_MODEL)
            self.options[s] = sorted(opts, key=lambda m: self.step_price(s, m))

    # ------------------------------------------------------------------ cost model

    def step_tokens(self, step: str, model: str) -> tuple[float, float]:
        obs = self.tok_obs.get((step, model)) or [o for (s, _m), v in self.tok_obs.items() if s == step for o in v]
        if obs:
            return statistics.fmean(o[0] for o in obs), statistics.fmean(o[1] for o in obs)
        return DEFAULT_TOKENS.get(step, (2000, 800))

    def step_price(self, step: str, model: str) -> float:
        if model == NONE_MODEL:
            return 0.0
        tin, tout = self.step_tokens(step, model)
        return self.c.models.get(model).cost(int(tin), int(tout))

    def combo_price(self, combo: dict[str, str]) -> float:
        return sum(self.step_price(s, m) for s, m in combo.items())

    # ------------------------------------------------------------------ evaluation

    async def evaluate(self, combo: dict[str, str], full: bool) -> EvalSummary | None:
        if full and self.screen_only:
            return None
        key = (tuple(sorted(combo.items())), full)
        if key in self._results:
            return self._results[key]
        if not full and (tuple(sorted(combo.items())), True) in self._results:
            return self._results[(tuple(sorted(combo.items())), True)]
        scns = self.scenarios if full else self.screen
        est = self.combo_price(combo) * len(scns) * 1.3  # judge + estimation slack
        remaining = self.c.ledger.remaining_usd
        if est > remaining or self.stop.is_set():
            self.tried.append(Tried(combo, "skipped_budget", None,
                                    f"estimated ${est:.4f} > remaining ${remaining:.4f}",
                                    self.c.ledger.snapshot()["spent_usd"]))
            self.log(f"  skip {fmt(combo)}: estimated ${est:.4f} > remaining ${remaining:.4f}")
            return None
        sel = Selection(steps={s: StepSelection(model=m) for s, m in combo.items()})
        n_calls_before = self.c.ledger.snapshot()["calls"]
        summary = await run_eval(self.c, scns, selection=sel, step_cache=self.cache, fallbacks=False,
                                 concurrency=self.concurrency, judge_model=self.judge, stop_event=self.stop)
        self._record_tokens(summary, combo)
        phase = "full" if full else "screen"
        note = "budget ran out during evaluation" if summary.budget_exhausted else ""
        self.tried.append(Tried(combo, phase, summary, note, self.c.ledger.snapshot()["spent_usd"]))
        self._results[key] = summary
        self.log(f"  {phase:6s} {fmt(combo)}  quality={summary.quality:.3f} acc={summary.accuracy:.3f} "
                 f"halluc={summary.hallucination_rate:.3f} cost/ans=${summary.cost_per_answer_usd:.5f} "
                 f"errors={summary.errors}  [spent ${self.c.ledger.snapshot()['spent_usd']:.4f}, "
                 f"new calls {self.c.ledger.snapshot()['calls'] - n_calls_before}]")
        return summary

    def _record_tokens(self, summary: EvalSummary, combo: dict[str, str]) -> None:
        for r in summary.results:
            for m in (r.answer or {}).get("usage", {}).get("models", []):
                self.tok_obs[(m["step"], m["model"])].append((m["input_tokens"], m["output_tokens"]))

    def passes(self, s: EvalSummary | None, threshold: float) -> bool:
        return bool(s) and not s.budget_exhausted and s.errors == 0 and s.quality >= threshold

    # ------------------------------------------------------------------ search

    async def run(self) -> tuple[dict[str, str] | None, bool]:
        # strongest = the most expensive real model on every step
        top = {s: [m for m in self.options[s] if m != NONE_MODEL][-1] for s in self.steps}
        self.log(f"steps: {self.steps}; options (cheapest first): {self.options}")
        self.log(f"screen set: {[x['id'] for x in self.screen]}")
        self.log("reference: strongest combination (screen first: cheap, and calibrates cost estimates)")
        ref_screen = await self.evaluate(top, full=False)
        if ref_screen is None:
            return None, False
        ref = await self.evaluate(top, full=True)
        if ref is None:
            self.log("! no full evaluation (budget or --screen-only): deciding on the screening set only")
            ref = ref_screen
        threshold = self.min_quality
        if not self.passes(ref, threshold):
            self.log(f"! the strongest combination scores {ref.quality:.3f} < bar {self.min_quality}; "
                     "searching for cheaper combinations that are no worse than it")
            threshold = ref.quality - 0.02
        current = dict(top)

        for rnd in range(self.max_rounds):
            changed = False
            order = sorted(self.steps, key=lambda s: -self.step_price(s, current[s]))
            for step in order:
                if self.stop.is_set():
                    break
                cheaper = [m for m in self.options[step] if self.step_price(step, m) < self.step_price(step, current[step])]
                for cand in cheaper:  # cheapest first
                    combo = {**current, step: cand}
                    scr = await self.evaluate(combo, full=False)
                    if scr is None:
                        continue
                    if scr.quality < threshold - SCREEN_MARGIN or scr.errors > len(self.screen) // 3:
                        continue
                    full = await self.evaluate(combo, full=True)
                    if full is None and not self.stop.is_set():
                        full = scr  # budget: decide on the screen result (flagged in the CSV)
                        self.tried[-1].note += "; decided on screening set only"
                    if self.passes(full, threshold):
                        self.log(f"  -> {step}: {current[step]} replaced by {cand}")
                        current = combo
                        changed = True
                        break
            if not changed or self.stop.is_set():
                break

        best = self.best(threshold)
        return best, bool(best) and threshold >= self.min_quality

    def best(self, threshold: float) -> dict[str, str] | None:
        """Cheapest passing combination on the full set; if the budget never allowed a
        full evaluation, the same on the screening set."""
        for phase in ("full", "screen"):
            done = [t for t in self.tried if t.phase == phase and t.summary]
            if not done:
                continue
            passing = [t for t in done if self.passes(t.summary, threshold)]
            if passing:
                return min(passing, key=lambda t: (t.summary.cost_per_answer_usd, t.summary.p95_latency_ms)).combo
            return max(done, key=lambda t: t.summary.quality).combo
        return None

    def fallbacks(self, step: str, chosen: str) -> list[str]:
        """Prefer models proven on this step in passing combinations, then stronger ones."""
        good = []
        for t in sorted((t for t in self.tried if t.phase == "full" and t.summary
                         and t.summary.quality >= self.min_quality),
                        key=lambda t: -t.summary.quality):
            m = t.combo[step]
            if m not in good and m not in (chosen, NONE_MODEL):
                good.append(m)
        rest = [m for m in reversed(self.options[step]) if m not in good and m not in (chosen, NONE_MODEL)]
        return good + rest

    def write_answers(self, path: Path) -> None:
        """Every answer of every evaluated combination, for auditing the scores."""
        with open(path, "w", encoding="utf-8") as f:
            for i, t in enumerate(self.tried, 1):
                for r in (t.summary.results if t.summary else []):
                    f.write(json.dumps({
                        "combo_id": i, "phase": t.phase, "models": t.combo, "id": r.id, "error": r.error,
                        "quality": round(r.score.quality, 4) if r.score else 0,
                        "missed_key_points": r.score.missed_key_points if r.score else [],
                        "unsupported": [c.text for c in r.score.claims if not c.supported] if r.score else [],
                        "answer": r.answer}, ensure_ascii=False) + "\n")

    def write_csv(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["combo_id", "phase", *[f"model_{s}" for s in self.steps], "n_scenarios", "quality",
                        "accuracy", "citation_recall", "hallucination_rate", "cost_per_answer_usd",
                        "p50_latency_ms", "p95_latency_ms", "errors", "meets_bar", "search_spend_usd",
                        "note"])
            for i, t in enumerate(self.tried, 1):
                s = t.summary
                w.writerow([i, t.phase, *[t.combo[st] for st in self.steps],
                            s.n if s else 0, round(s.quality, 4) if s else "", round(s.accuracy, 4) if s else "",
                            round(s.citation_recall, 4) if s else "", round(s.hallucination_rate, 4) if s else "",
                            round(s.cost_per_answer_usd, 6) if s else "",
                            round(s.p50_latency_ms) if s else "", round(s.p95_latency_ms) if s else "",
                            s.errors if s else "", (s.quality >= self.min_quality and s.errors == 0) if s else "",
                            round(t.spend_so_far, 6), t.note])


def stratified(scenarios: list[dict], n: int) -> list[dict]:
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for s in scenarios:
        by_cat[s.get("category", "")].append(s)
    out, cats = [], sorted(by_cat)
    i = 0
    while len(out) < min(n, len(scenarios)):
        cat = cats[i % len(cats)]
        if by_cat[cat]:
            out.append(by_cat[cat].pop(0))
        i += 1
    return out


def fmt(combo: dict[str, str]) -> str:
    return " ".join(f"{s}={m}" for s, m in combo.items())


async def optimize(scenarios: list[dict], *, min_quality: float, budget_usd: float, selected_path: Path,
                   csv_path: Path, screen_n: int = 6, concurrency: int = 8, judge_model: str | None = None,
                   screen_only: bool = False, cache_path: Path | None = None,
                   components: Components | None = None, log=print) -> tuple[Selection | None, bool, Optimizer]:
    c = components or build_components(ledger=BudgetLedger(budget_usd), response_cache=False)
    opt = Optimizer(c, scenarios, min_quality, screen_n=screen_n, concurrency=concurrency,
                    judge_model=judge_model, screen_only=screen_only, cache_path=cache_path, log=log)
    try:
        best, meets = await opt.run()
    finally:
        opt.write_csv(csv_path)
        opt.write_answers(csv_path.with_name(csv_path.stem + "_answers.jsonl"))
    if best is None:
        log("no combination could be evaluated within the budget; config/selected.yaml not written")
        return None, False, opt
    sel = Selection(steps={s: StepSelection(model=m, fallbacks=opt.fallbacks(s, m)) for s, m in best.items()},
                    min_quality=min_quality,
                    source=f"optimize: {'meets' if meets else 'DOES NOT MEET'} bar {min_quality}; "
                           f"search spent ${c.ledger.snapshot()['spent_usd']:.4f} of ${budget_usd}")
    save_selection(selected_path, sel)
    log(f"selected: {fmt(best)}  ({sel.source})")
    return sel, meets, opt
