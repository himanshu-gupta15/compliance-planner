# Compliance Planner: write-up

> **TODO before submitting:** fill the sections marked TODO with numbers from a real run
> (`optimize` → `reports/optimize.csv`, `planner eval` → `reports/eval_summary.json`).
> Everything else describes what is built and what was measured offline.

## 1. Pipeline and documents

`analyze (model) → retrieve (BM25) → draft (model) → check citations (code) → verify (model, optional)`

- **Analyze** (small model, about 1k tokens). Turns the scenario into actors, the issues it
  raises, and 6–10 search queries written in circular vocabulary ("empanelment of algo
  provider"). Users rarely write in regulatory terms; this step bridges the gap cheaply.
- **Retrieve** (no model, $0). BM25 over page-bounded chunks of about 1,100 characters,
  each carrying its document's subject. Queries are fused with reciprocal-rank fusion.
  - Chunks from superseded documents are down-weighted.
  - For a hit in an amended document, the best passage of the document that amends it is
    pulled in too.
  - Lexical search suits this corpus: exact terms like "black box", "static IP" and circular
    numbers matter, and it needs no embedding model in the configuration.
- **Draft** (the expensive step). Sees about 14 passages labelled `[E3] document | page |
  issuer | date | in force / AMENDED by …`. It must cite an evidence id plus a verbatim quote
  for every plan and not-allowed item. It must move anything unsupported to open questions,
  and follow the later in-force document when documents conflict, saying which one.
  Because the model cites evidence ids, not file names, it cannot invent a document or a
  page.
- **Check citations** (code, $0). Every quote must occur in the cited passage, exactly or
  ≥ 0.85 fuzzy; fuzzy matches are replaced by the real source text. Otherwise the citation
  is dropped. A plan step left without citations is removed; a not-allowed item left
  without citations becomes an open question.
- **Verify** (optional model). Judges whether each quote actually supports its claim. The
  optimizer may switch it off if quality holds without it.

**Document preparation.** PDFs are read page by page. Word files are split on the page
breaks Word stored at its last render, so page numbers match what a reader sees. Issuer,
date, circular number and subject are extracted by rules. "Amends" and "supersedes" links
come from how documents cite each other (by circular number, or "circular dated <date>")
and the surrounding wording. Each document gets a status: in force, amended or superseded.
`config/documents.yaml` overrides anything the rules get wrong.

## 2. Model search

The search is greedy coordinate descent from the strongest combination:

1. Screen on 6 stratified scenarios, then evaluate on the full set.
2. Take the most expensive step and try its cheaper models, cheapest first. A candidate
   gets a full evaluation only if it screens within 0.1 of the bar. Keep the first that
   passes on the full set.
3. Move on to the next step; sweep again if anything changed.

This costs O(steps × models) evaluations instead of models³.

A step cache keyed on (step, model, exact input) shares work between combinations with
the same prefix. In the offline run, switching verify off needed **0** new calls. Every
call reserves its worst case on a ledger capped at `--budget-usd`, so the search cannot
overspend. If full evaluations do not fit the budget, it decides on screening results
and flags this in the CSV.

**Results.** TODO: paste the rows of `reports/optimize.csv` from the real run (models,
quality, hallucination rate, cost per answer, p50/p95, search spend).

| analyze | draft | verify | quality | halluc. | $/answer | p50 / p95 ms |
|---|---|---|---|---|---|---|
| TODO | | | | | | |

## 3. Cost per answer: before and after

TODO. "Before" is the strongest combination (row 1 of the CSV); "after" is the selected
one.

What drives cost: the draft step is about 80% of the tokens (the evidence passages).
Levers, in order of effect:

- a cheaper drafter where quality allows
- verify switched off when the deterministic quote check already removes fabricated quotes
- a small model for analyze
- the response cache for repeated scenarios

## 4. A wrong answer, how it was caught, what changed

TODO from the real run. To find candidates, look in `reports/eval_answers.jsonl` →
`unsupported_claims`, and at the response `warnings`.

Typical failures and their guards:

| failure | how it is caught | what removes it |
|---|---|---|
| Quote paraphrased or invented | Deterministic check: quote not in the passage | Citation dropped |
| Claim says more than its quote | Verify step or judge | Claim removed |
| Rule from a superseded circular | Status labels in the evidence headers | Supersession expansion |

## 5. What broke under parallel load or provider failure, and the fixes

These are measured offline: fake provider with 30% HTTP 500s on the primary model, tight
RPM limits, and `planner loadtest` with 60 requests at concurrency 25.

1. **Bursts failed instead of queuing.** 21 of 60 requests got 429. When a model's
   60-second window was full, the router waited at most 15 s and then gave up, although
   the request deadline was 180 s.
   - **Fix:** try every model in the chain (each waits ≤ 3 s), then queue for the one
     that frees up first, within the deadline.
   - **Result:** 60/60 succeed. Every model peaks exactly at its RPM limit, and the
     provider's own count agrees.
2. **Cost totals did not reconcile.** The sum of per-response costs was $0.021 below the
   ledger. Requests that failed at a later step had already paid for earlier steps, and
   that spend was invisible.
   - **Fix:** error responses carry `cost_usd`.
   - **Result:** the sum now equals the ledger exactly (difference 0.0).
3. **The budget edge is under-used, by design.** With `TOTAL_BUDGET_USD=0.03` and 25
   parallel requests, 13 got `503 budget_exhausted` at $0.012 spent. Worst-case
   reservations (conservative token estimate + `max_tokens`) are held while calls are in
   flight. This trades budget use for a guarantee of never overspending.
4. **Falling back raises cost.** When the cheap model hit its RPM limit, 4 of 22 drafts
   fell back to a model 7× more expensive. The fallback order prefers models proven in
   passing combinations; the per-request cap bounds the worst case.

Other things found by running the system:

- An upper-case letterhead was not recognised as SEBI (now case-insensitive).
- The optimizer refused to start when the full reference evaluation did not fit the
  budget (now it screens first).

## 6. Next week

- Hybrid retrieval: BM25 plus embeddings from a configured OpenAI-compatible
  `/embeddings` model, plus a small reranker.
- A larger eval set with real page citations, and a judge-calibration set.
- Shared rate-limit and budget state (Redis) for several replicas.
- Streaming responses.
- Prompt caching for the fixed system prompts.
- Clause-level amendment tracking: which paragraph replaced which, not only which
  document.
