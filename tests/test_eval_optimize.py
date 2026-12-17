import csv

import yaml

from planner.evaluation.runner import run_eval
from planner.evaluation.scoring import key_point_hit, score_answer, section_texts
from planner.llm.budget import BudgetLedger
from planner.optimize.search import optimize, stratified
from planner.service import build_components
from tests.conftest import settings_for

SCN = [
    {"id": "T1", "category": "plan", "scenario": "A broker wants to offer algos to retail clients via API.",
     "key_points": [{"id": "K1", "section": "any", "match": [["empanel"], ["algo provider"]], "citations": [{"doc": "2025/0001", "page": 1, "quote": "x"}]}]},
    {"id": "T2", "category": "not_allowed", "scenario": "A fintech wants to share one API key across users.",
     "key_points": [{"id": "K1", "section": "any", "match": [["api key"]], "citations": [{"doc": "retail_algo", "page": 1, "quote": "x"}]}]},
    {"id": "T3", "category": "amended", "scenario": "When must brokers register algo products under the timeline?",
     "key_points": [{"id": "K1", "section": "any", "match": [["algo"]], "citations": [{"doc": "NSE/TEST/12345", "page": 1, "quote": "x"}]}]},
]


def test_key_point_matching():
    ans = {"plan": [{"step": "Get the algo provider empanelled", "why": "", "citations": []}],
           "not_allowed": [], "open_questions": [{"question": "What is the OPS threshold?", "why_unclear": ""}]}
    t = section_texts(ans)
    assert key_point_hit({"section": "plan", "match": [["empanel"], ["algo provider", "vendor"]]}, t)
    assert not key_point_hit({"section": "not_allowed", "match": [["empanel"]]}, t)
    assert key_point_hit({"section": "open_questions", "match": [["threshold"]]}, t)


def test_hallucination_scoring(corpus):
    idx = corpus["index"]
    good = {"document": "01_sebi_retail_algo.pdf", "page": 2,
            "quote": "unique vendor client specific API key and static IP"}
    bad_page = {**good, "page": 1}
    ans = {"plan": [{"step": "Issue unique vendor client specific API keys bound to a static IP", "why": "",
                     "citations": [good]},
                    {"step": "Anything", "why": "", "citations": [bad_page]},
                    {"step": "No citation", "why": "", "citations": []}],
           "not_allowed": [], "open_questions": []}
    sc = score_answer({"key_points": [{"id": "K1", "section": "any", "match": [["api key"]], "citations": [{"doc": "2025/0001"}]}]}, ans, idx)
    assert len(sc.claims) == 3 and sc.unsupported == 2
    assert abs(sc.hallucination_rate - 2 / 3) < 1e-9
    assert sc.citation_recall == 1.0
    # a judge verdict can overrule a verified quote
    sc2 = score_answer({"key_points": []}, ans, idx, judge_verdicts={0: False})
    assert sc2.unsupported == 3


async def test_eval_runs(components):
    summ = await run_eval(components, SCN, concurrency=3)
    assert summ.n == 3 and summ.errors == 0
    assert 0 <= summ.quality <= 1 and summ.cost_per_answer_usd > 0


def test_stratified():
    s = [{"id": i, "category": c} for i, c in enumerate("aaabbc")]
    assert {x["category"] for x in stratified(s, 3)} == {"a", "b", "c"}


async def test_optimize_picks_cheapest_passing_and_respects_budget(corpus, tmp_path, fake_transport):
    s = settings_for(corpus, tmp_path)
    budget = 0.5
    c = build_components(s, ledger=BudgetLedger(budget), transport=fake_transport, response_cache=False)
    sel_path, csv_path = tmp_path / "selected.yaml", tmp_path / "optimize.csv"
    sel, meets, opt = await optimize(SCN, min_quality=0.0, budget_usd=budget, selected_path=sel_path,
                                     csv_path=csv_path, screen_n=2, components=c, log=lambda *_: None)
    assert meets
    assert c.ledger.snapshot()["spent_usd"] <= budget
    data = yaml.safe_load(sel_path.read_text())
    # with a bar of 0 the cheapest option wins everywhere (verify switched off)
    assert data["steps"]["verify"]["model"] == "none"
    assert data["steps"]["analyze"]["model"] == "fake-cheap"
    assert data["steps"]["draft"]["model"] == "fake-cheap"
    assert data["steps"]["draft"]["fallbacks"]
    rows = list(csv.DictReader(open(csv_path)))
    assert rows and {"quality", "hallucination_rate", "cost_per_answer_usd", "p50_latency_ms",
                     "p95_latency_ms"} <= set(rows[0])
    assert opt.cache.hits > 0  # shared prefixes were reused, not re-bought


async def test_optimize_stops_at_budget(corpus, tmp_path, fake_transport):
    s = settings_for(corpus, tmp_path)
    budget = 0.002
    c = build_components(s, ledger=BudgetLedger(budget), transport=fake_transport, response_cache=False)
    sel, meets, opt = await optimize(SCN, min_quality=0.5, budget_usd=budget, selected_path=tmp_path / "s.yaml",
                                     csv_path=tmp_path / "o.csv", screen_n=2, components=c, log=lambda *_: None)
    assert c.ledger.snapshot()["spent_usd"] <= budget
    assert any(t.phase == "skipped_budget" or (t.summary and t.summary.budget_exhausted) for t in opt.tried)


def test_empty_answer_gets_no_credit(corpus):
    scn = SCN[0]
    sc = score_answer(scn, {"plan": [], "not_allowed": [], "open_questions": []}, corpus["index"])
    assert sc.quality == 0


def test_terms_match_at_word_start():
    t = section_texts({"plan": [{"step": "It develops advantages", "why": ""}]})
    assert not key_point_hit({"section": "plan", "match": [["ops"]]}, t)
    assert not key_point_hit({"section": "plan", "match": [["tag"]]}, t)


def test_step_cache_survives_interruption(tmp_path):
    from planner.llm.router import CallRecord
    from planner.pipeline.planner import StepCache

    path = tmp_path / "steps.jsonl"
    StepCache(path).put("k", {"plan": []}, [CallRecord("draft", "m", True, 10, 5, 0.1, 20.0)])
    with open(path, "a") as f:
        f.write('{"key": "half')  # the process was killed mid-write
    parsed, calls = StepCache(path).get("k")
    assert parsed == {"plan": []} and calls[0].cost_usd == 0.1


async def test_screen_only_never_runs_the_full_set(corpus, tmp_path, fake_transport):
    c = build_components(settings_for(corpus, tmp_path), ledger=BudgetLedger(0.5), transport=fake_transport,
                         response_cache=False)
    sel, _, opt = await optimize(SCN, min_quality=0.0, budget_usd=0.5, selected_path=tmp_path / "s.yaml",
                                 csv_path=tmp_path / "o.csv", screen_n=2, screen_only=True, components=c,
                                 log=lambda *_: None)
    assert sel is not None
    assert {t.phase for t in opt.tried} == {"screen"}
