"""Command line.

  planner ingest                       build the document index
  planner serve [--port 8000]          run the API
  planner eval --eval eval/scenarios.jsonl [--judge MODEL_ID]
  planner eval-check --eval eval/scenarios.jsonl   check the eval set against the corpus
  planner loadtest --url http://localhost:8000 --n 50 --concurrency 25
  optimize --eval eval/scenarios.jsonl --min-quality 0.8 --budget-usd 5
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from planner.config import ROOT, Settings


def _p(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else Path.cwd() / p


# ---------------------------------------------------------------------------- ingest


def cmd_ingest(args) -> int:
    from planner.corpus.ingest import build_index, describe

    s = Settings.from_env()
    idx = build_index(s.docs_dir, s.index_dir, ROOT / "config" / "documents.yaml")
    print(describe(idx))
    print(f"\nindex written to {s.index_dir}")
    return 0


# ---------------------------------------------------------------------------- serve


def cmd_serve(args) -> int:
    import uvicorn

    uvicorn.run("planner.api.app:app_factory", factory=True, host=args.host, port=args.port,
                workers=1, log_level=os.environ.get("LOG_LEVEL", "info").lower())
    return 0


# ---------------------------------------------------------------------------- eval


def cmd_eval(args) -> int:
    from planner.evaluation.runner import load_scenarios, run_eval, write_reports
    from planner.llm.budget import BudgetLedger
    from planner.service import build_components

    scenarios = load_scenarios(_p(args.eval))
    s = Settings.from_env()
    budget = args.budget_usd if args.budget_usd is not None else s.total_budget_usd
    c = build_components(s, ledger=BudgetLedger(budget), response_cache=False)
    print(f"evaluating {len(scenarios)} scenarios with "
          f"{ {k: v.model for k, v in c.selection.steps.items()} } (judge: {args.judge or 'lexical'})")

    async def go():
        try:
            return await run_eval(c, scenarios, concurrency=args.concurrency, judge_model=args.judge,
                                  per_request_cap=s.max_cost_per_request_usd)
        finally:
            await c.router.aclose()

    summ = asyncio.run(go())
    out = _p(args.out)
    write_reports(summ, out)
    print(json.dumps(summ.row(), indent=2))
    print(f"eval spend: ${c.ledger.snapshot()['spent_usd']:.4f}; reports in {out}/eval*.{{csv,json,jsonl}}")
    return 0 if summ.errors == 0 else 1


def cmd_eval_check(args) -> int:
    """Check that every expected document resolves to an indexed document and every
    key-point term occurs somewhere in the corpus (catches eval specs that cannot match)."""
    from planner.corpus.index import BM25Index
    from planner.evaluation.runner import load_scenarios
    from planner.evaluation.scoring import resolve_doc

    s = Settings.from_env()
    if not BM25Index.exists(s.index_dir):
        print("no index: run `planner ingest` first")
        return 2
    idx = BM25Index.load(s.index_dir)
    corpus = " ".join(" ".join(p) for p in idx.pages.values()).lower().replace("-", " ")
    corpus = " ".join(corpus.split())
    scenarios = load_scenarios(_p(args.eval))
    problems = 0
    cats: dict[str, int] = {}
    for scn in scenarios:
        cats[scn.get("category", "?")] = cats.get(scn.get("category", "?"), 0) + 1
        for ed in scn.get("expected_docs", []):
            hits = resolve_doc(ed["doc"], idx)
            if not hits:
                problems += 1
                print(f"{scn['id']}: expected doc {ed['doc']!r} matches no indexed document")
            elif len(hits) > 1 and args.verbose:
                print(f"{scn['id']}: expected doc {ed['doc']!r} matches {len(hits)} documents: {hits}")
        for kp in scn.get("key_points", []):
            for group in kp.get("match", []):
                if not any(" ".join(t.lower().replace("-", " ").split()) in corpus for t in group):
                    if kp.get("section") != "open_questions":
                        problems += 1
                        print(f"{scn['id']}/{kp.get('id')}: none of {group} occurs anywhere in the corpus")
    print(f"\n{len(scenarios)} scenarios by category: {cats}")
    print(f"{problems} problem(s)")
    return 1 if problems else 0


# ---------------------------------------------------------------------------- loadtest


def cmd_loadtest(args) -> int:
    import httpx

    from planner.evaluation.runner import load_scenarios

    scenarios = [s["scenario"] for s in load_scenarios(_p(args.eval))]

    async def go():
        async with httpx.AsyncClient(base_url=args.url, timeout=300) as cl:
            before = (await cl.get("/v1/usage")).json()
            sem = asyncio.Semaphore(args.concurrency)
            results = []

            async def one(i):
                async with sem:
                    body = {"scenario": f"{scenarios[i % len(scenarios)]} (load test #{i})"}
                    if args.max_cost_usd:
                        body["max_cost_usd"] = args.max_cost_usd
                    t0 = time.perf_counter()
                    r = await cl.post("/v1/plan", json=body)
                    dt = (time.perf_counter() - t0) * 1000
                    j = r.json()
                    cost = j.get("usage", {}).get("cost_usd") or j.get("error", {}).get("cost_usd") or 0.0
                    results.append((r.status_code, dt, cost, j.get("error", {}).get("type")))

            t0 = time.perf_counter()
            await asyncio.gather(*(one(i) for i in range(args.n)))
            wall = time.perf_counter() - t0
            after = (await cl.get("/v1/usage")).json()
        codes: dict = {}
        for st, _, _, et in results:
            k = f"{st}" + (f" {et}" if et else "")
            codes[k] = codes.get(k, 0) + 1
        lat = sorted(r[1] for r in results if r[0] == 200)
        resp_cost = sum(r[2] for r in results)
        ledger_cost = after["spent_usd"] - before["spent_usd"]
        print(f"{args.n} requests, concurrency {args.concurrency}, wall {wall:.1f}s")
        print(f"status: {codes}")
        if lat:
            print(f"latency ms p50={lat[len(lat) // 2]:.0f} p95={lat[int(len(lat) * 0.95) - 1]:.0f} max={lat[-1]:.0f}")
        print(f"sum of per-response cost (incl. spend of failed requests) ${resp_cost:.6f} vs ledger delta "
              f"${ledger_cost:.6f} -> diff {abs(resp_cost - ledger_cost):.2e}")
        print("per-model peak requests / tokens in any 60s window vs limits:")
        for mid, v in after.get("per_model_peak_window", {}).items():
            if v["requests"]:
                flag = "OK" if v["requests"] <= v["rpm_limit"] and v["tokens"] <= v["tpm_limit"] else "OVER"
                print(f"  {mid}: {v['requests']}/{v['rpm_limit']} req, {v['tokens']}/{v['tpm_limit']} tok  {flag}")

    asyncio.run(go())
    return 0


# ---------------------------------------------------------------------------- optimize


def optimize_main(argv: list[str] | None = None) -> int:
    from planner.evaluation.runner import load_scenarios
    from planner.optimize.search import optimize

    ap = argparse.ArgumentParser(prog="optimize", description="pick the cheapest model per step that meets a quality bar")
    ap.add_argument("--eval", required=True)
    ap.add_argument("--min-quality", type=float, default=0.8)
    ap.add_argument("--budget-usd", type=float, required=True, help="hard cap on what the search may spend")
    ap.add_argument("--screen", type=int, default=6, help="scenarios in the screening subset")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--judge", default=None, help="model id used to judge citation support (default: lexical)")
    ap.add_argument("--selected", default=os.environ.get("SELECTED_CONFIG", "config/selected.yaml"))
    ap.add_argument("--csv", default="reports/optimize.csv")
    a = ap.parse_args(argv)
    scenarios = load_scenarios(_p(a.eval))
    sel, meets, opt = asyncio.run(optimize(scenarios, min_quality=a.min_quality, budget_usd=a.budget_usd,
                                           selected_path=_p(a.selected), csv_path=_p(a.csv), screen_n=a.screen,
                                           concurrency=a.concurrency, judge_model=a.judge))
    print(f"wrote {a.csv}" + (f" and {a.selected}" if sel else ""))
    return 0 if meets else 2


# ---------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="planner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ingest").set_defaults(fn=cmd_ingest)
    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="0.0.0.0")
    sp.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    sp.set_defaults(fn=cmd_serve)
    ep = sub.add_parser("eval")
    ep.add_argument("--eval", default="eval/scenarios.jsonl")
    ep.add_argument("--judge", default=None)
    ep.add_argument("--concurrency", type=int, default=8)
    ep.add_argument("--budget-usd", type=float, default=None)
    ep.add_argument("--out", default="reports")
    ep.set_defaults(fn=cmd_eval)
    cp = sub.add_parser("eval-check")
    cp.add_argument("--eval", default="eval/scenarios.jsonl")
    cp.add_argument("--verbose", action="store_true")
    cp.set_defaults(fn=cmd_eval_check)
    lp = sub.add_parser("loadtest")
    lp.add_argument("--url", default="http://localhost:8000")
    lp.add_argument("--eval", default="eval/scenarios.jsonl")
    lp.add_argument("--n", type=int, default=50)
    lp.add_argument("--concurrency", type=int, default=25)
    lp.add_argument("--max-cost-usd", type=float, default=None)
    lp.set_defaults(fn=cmd_loadtest)
    op = sub.add_parser("optimize", add_help=False)
    op.set_defaults(fn=None)
    args, rest = ap.parse_known_args(argv)
    if args.cmd == "optimize":
        return optimize_main(rest)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
