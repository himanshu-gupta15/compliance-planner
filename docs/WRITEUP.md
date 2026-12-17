# Compliance Planner: write-up

**Read this first.** I did not have the document zip, so unless noted, the numbers below come from 16 official SEBI/NSE algo-trading documents (471 pages) that I downloaded from the public sites (`scripts/fetch_public_corpus.py`). The models are small local ones (Qwen2.5 1.5B, 3B and 7B, 4-bit, on a laptop). Their prices are **notional**: I set them so that cost could be optimised and capped. Other documents go in `data/raw/`; other models go in `config/models.yaml`. Neither needs a code change.

## 1. Pipeline and document preparation

`analyze (model) → retrieve (BM25) → draft (model) → check quotes (code) → verify (model, optional)`

- **Analyze** turns the scenario into search queries in circular vocabulary. Users say "my app"; circulars say "empanelment of algo provider".
- **Retrieve** fuses those queries, the scenario and four standing queries (empanelment, tagging, API keys and static IP, running on broker servers) by rank. When a hit is in an amended document, it also pulls the matching passage of the amending one. Without any model queries, standing queries and fusion tuning raised the required rules found from 33 to 37 of 49 (tuned on the same 26 scenarios, so treat this as optimistic). I chose keyword search because exact terms ("static IP", circular numbers) matter here, and it costs nothing.
- **Draft** cites evidence ids and copies quotes. It never types a file name or page, so it cannot invent one.
- **Check quotes** is plain code: each quote must occur in the cited passage, or the citation is dropped. A plan step with no citation left is removed; a "not allowed" item becomes an open question.
- **Verify** asks a model whether the quote supports the claim.

**Documents.** PDF and Word files are split by page. Issuer, date, circular number and "amends / supersedes" links are read by rules, with corrections in `config/documents.yaml`. This gives each document a status (in force, amended, superseded), and the draft sees newest evidence first, with older rules labelled.

## 2. Model search and results

Start from the strongest model in every step. Take the most expensive step and try cheaper models, cheapest first; keep the first that meets the bar, then move to the next step and repeat until nothing changes. Candidates are screened on 6 scenarios before a full run on all 26. Results of identical step inputs are cached, so combinations share work, and every call reserves its worst-case cost first, so the search cannot exceed `--budget-usd`.

Quality = 0.6 × required rules stated correctly + 0.2 × required citations found + 0.2 × share of claims grounded. An empty answer scores 0.

**Status: the full search is still running on the laptop (1–2 minutes per answer), so there is no complete table yet.** The finished table will be `reports/optimize.csv`. So far I only have the 6-scenario screen of the strongest combination:

| analyze / draft / verify | quality | rules correct | hallucination rate | $/answer (notional) |
|---|---|---|---|---|
| 7B / 7B / 7B, before the prompt fixes, run 1 | 0.522 | 0.264 | 0.200 | 0.00132 |
| 7B / 7B / 7B, before the prompt fixes, run 2 | 0.458 | 0.181 | 0.286 | 0.00134 |
| 7B / 7B / 7B, after the prompt and retrieval fixes | **0.682** | 0.500 | 0.118 | 0.00146 |

Two things follow. These small models are still below the 0.8 bar, so I expect the search to report that nothing passes. And two runs of the same setup differ by 0.06, so six scenarios can only reject clearly bad candidates.

## 3. Cost per answer

**Before:** about $0.0015 for the strongest local combination, at notional prices. **After:** not measured yet; it needs the finished search. The draft step drives the cost, because it reads up to 18,000 characters of evidence and writes the longest output. The levers are a cheaper drafter, switching verify off, and the response cache for repeated scenarios.

## 4. A wrong answer, and what I changed

**Invented rule.** Asked about a fintech app using a broker's API, the 7B drafter wrote that the app "must obtain SEBI registration". The passage it cited does not say so. The verify step rejected it and the step was removed. Reading the saved drafts, I found two faults of my own. Example phrases in my prompt were being copied into answers, and the verifier saw the drafter's reasoning instead of the quote, so it also rejected some correct claims. I removed the examples and now show it the quote in context. That scenario now scores 1.0 on required rules with no unsupported claims. Another (a research analyst selling a strategy) still scores 0: the verifier rejects its correct registration step.

**Outdated rule.** Asked when the framework starts, the 7B model answered August 1, 2025, although a later circular moving the date to April 1, 2026 was in its evidence. I put the newest evidence first and labelled older rules. The answer moved to October 1, 2025, an intermediate date, so it is **still wrong**. Every quote was real, so the quote check cannot catch this; only the eval did.

## 5. What broke under load and provider failure

Load tests use a fake provider (no model quality involved) with the real documents, 60 requests/minute per model, and 30% HTTP 500s on the first-choice model. The "before" figures come from an earlier run on synthetic documents.

| test | before | after the fix |
|---|---|---|
| 60 requests, 25 at a time | 21 of 60 failed with 429: the router gave up when a model's minute was full | 60 of 60 succeed: try each model, then queue for the first free one. p50 3.2 s, p95 58 s (waiting for quota) |
| Sum of response costs vs ledger | $0.021 apart: requests that failed late had already spent money | equal: errors also report `cost_usd` |
| 25 in parallel, $0.03 total budget | no bug | 24 served, 1 refused with `budget_exhausted`; $0.025 spent |

No model exceeded its limit. Real documents also broke things the synthetic ones had not: quote matching took seconds per page and blocked the server (now linear time), and an NSE annexure quoted SEBI's circular number and was mistaken for that circular (own number is now read only from the letterhead).

## 6. Next week

- Run the search on stronger hosted models, with real prices.
- Add embeddings and a reranker: 12 of 49 required rules are still not retrieved from the scenario alone.
- Track amendments by clause, not by document.
- OCR: one NSE page shows "on brokers' cloud" but its text layer omits it.
- Have a compliance officer review the 26 eval scenarios, which I wrote from the source text.
- Move rate-limit and budget state to Redis, so several replicas can share it.
