# Compliance Planner

Given a business scenario, the Compliance Planner proposes a **compliant way to do it**
under SEBI and NSE rules on algorithmic trading:

- **plan**: steps and conditions, each with the rule that requires it and a citation
  (document, page, verbatim quote)
- **not allowed**: what the rules forbid, with the nearest allowed alternative
- **open questions**: what the documents do not settle

It uses only the documents in `data/raw`. Where documents conflict, it follows the
one in force and says which it relied on. *This is an engineering exercise, not legal advice.*

```
scenario ─► analyze (model) ─► retrieve (BM25, in-force aware) ─► draft (model)
        ─► check citations (deterministic) ─► verify (model, optional) ─► answer
```

The model for each step is chosen by `optimize`. It picks the cheapest combination
that meets a quality bar on the eval set, with a hard cap on what the search may spend.

---

## 1. Quick start

```bash
cp .env.example .env                  # add the API keys of the models you want
cp <documents>.zip data/raw/          # the SEBI/NSE documents; unpacked on first start
docker compose up --build             # API on http://localhost:8000
```

On first start the service builds the document index from `data/raw`. Without
documents it starts, and `/v1/plan` answers `503 not_ready`.

```bash
curl -s localhost:8000/v1/plan -H 'content-type: application/json' \
  -d '{"scenario": "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?", "max_cost_usd": 0.05}'
```

**No keys? Offline demo.** A fake provider speaks both APIs and builds answers
mechanically from the evidence. It is not a model, but it exercises the whole system:

```bash
MODELS_CONFIG=config/models.fake.yaml docker compose --profile demo up --build
```

Local (no Docker): `uv venv -p 3.12 && uv pip install -e '.[dev]' ./client`, then the
`planner` and `optimize` commands below.

## 2. Configure models and keys

All models live in [config/models.yaml](config/models.yaml). Adding, removing or
swapping a model is a change to that file only, never code:

```yaml
models:
  - id: small-fast                 # your name for it
    api: openai                    # openai (any Chat Completions endpoint) | anthropic (Messages API)
    base_url: https://api.groq.com/openai/v1
    api_key_env: GROQ_API_KEY      # key read from this environment variable
    model: llama-3.1-8b-instant
    price_per_million_tokens: {input: 0.05, output: 0.08}
    limits: {requests_per_minute: 30, tokens_per_minute: 6000}
    # optional: timeout_s, max_output_tokens, json_mode, max_tokens_param,
    #           send_temperature, extra_headers, extra_body, limits.max_concurrency
```

- A model whose `api_key_env` is not set is skipped. Omit `api_key_env` for local
  servers (Ollama, vLLM, LM Studio).
- `${VAR}` and `${VAR:-default}` are expanded in any value, e.g. in `base_url`.
- Models that reject `temperature`, `max_tokens` or `response_format` are adapted to
  automatically from their error message.
- **Prices must be right.** Cost caps and the optimizer trust them.
- Use another file with `MODELS_CONFIG=path/to/models.yaml`.

After changing models, run `optimize` again. It writes
[config/selected.yaml](config/selected.yaml) with the model and fallback chain for each
step. Until it has run, every step uses the first available model.

**Cost caps** (environment variables, see [.env.example](.env.example)):

| variable | meaning |
|---|---|
| `MAX_COST_PER_REQUEST_USD` | cap per request (default 0.10); a request may pass a lower `max_cost_usd` |
| `TOTAL_BUDGET_USD` | total the service may spend (default 20), persisted in `LEDGER_PATH` across restarts |

Before every model call, its worst-case cost (conservative input estimate plus
`max_tokens` of output) is reserved against both caps under one lock. A call that
could cross a cap is never sent, so parallel requests cannot jointly overspend.
After the call, the reservation is replaced by the actual cost.

### Local models (no keys)

[config/models.local.yaml](config/models.local.yaml) describes three small open models
served by [llama.cpp](https://github.com/ggml-org/llama.cpp). These produced the numbers in
the write-up. Download the GGUF files, then:

```bash
llama-server -m Qwen2.5-7B-Instruct-Q4_K_M.gguf     --port 8087 -c 14336 -np 1 -cram 0 &
llama-server -m qwen2.5-3b-instruct-q4_k_m.gguf     --port 8083 -c 14336 -np 1 -cram 0 &
llama-server -m qwen2.5-1.5b-instruct-q4_k_m.gguf   --port 8081 -c 14336 -np 1 -cram 0 &
export MODELS_CONFIG=config/models.local.yaml SELECTED_CONFIG=config/selected.local.yaml
export REQUEST_DEADLINE_S=900        # a laptop needs 1-2 minutes per answer
```

From Docker, also set `LOCAL_LLM_HOST=http://host.docker.internal`.

## 3. Documents

```bash
planner ingest        # (docker: docker compose run --rm api planner ingest)
```

This loads every PDF and DOCX in `data/raw` (a zip there is unpacked) and prints, per
document: issuer, date, circular number, and which documents it amends or supersedes.
**Check that list.** Annexures and FAQs often carry no number or date of their own; add those
in [config/documents.yaml](config/documents.yaml) and run `planner ingest` again. Restart the
API after re-ingesting.

**Which documents were used here.** The assignment's zip was not available during
development. The system was built and evaluated on a stand-in: 16 official SEBI and NSE
documents (471 pages, PDF and Word) from the regulators' own sites.
`python scripts/fetch_public_corpus.py` downloads the same set.

**Known limitation.** Some PDFs store a few words in a font with no text mapping, so no text
extractor can read them (NSE/INVG/67858 p.6 loses "on brokers' cloud"). Scanned pages are
reported at ingest but not read. Both would need OCR.

## 4. Run the evaluation

```bash
planner eval-check --eval eval/scenarios.jsonl     # verify the gold citations; no model calls
planner eval --eval eval/scenarios.jsonl [--judge MODEL_ID]
```

[eval/scenarios.jsonl](eval/scenarios.jsonl) has 26 scenarios: 10 plan, 8 not-allowed, 4 the
documents do not settle, and 4 where an older document was amended. Each has key points, and
each key point lists the citations (document, page, quote) that state the rule.

`eval-check` confirms that every gold quote is on its stated page. **Run it first on a
different document set**: documents are matched by circular number, not by file name, and it
reports any that are missing. Edit scenarios in
[scripts/make_scenarios.py](scripts/make_scenarios.py), then run it.

`planner eval` runs the configured selection and writes `reports/eval.csv` (one row per
scenario), `reports/eval_summary.json` and `reports/eval_answers.jsonl` (every answer, with its
unsupported claims).

**How each metric is measured**

| metric | measurement |
|---|---|
| accuracy | Share of key points present in the right section of the answer (plan / not_allowed / open_questions). Each is an AND of OR-groups of word stems, so paraphrase matches. Deterministic and free. It checks that a point is made, not that the sentence around it is right. |
| citation recall | Share of key points for which the answer cites at least one document that states the rule. |
| hallucination rate | Unsupported claims ÷ all claims (plan steps and not-allowed items). Unsupported means: no citation; the quote is not on the cited page (re-checked against the page text, independently of the pipeline); or the citation does not say what is claimed. The last is decided by a judge model with `--judge`. Without one it uses word overlap between the claim and the text around the quote, which is crude. |
| quality | 0.6 × accuracy + 0.2 × citation recall + 0.2 × (1 − hallucination rate). An error, or an answer with no claims where some were expected, gets no grounding credit. This is what `--min-quality` refers to. |
| cost per answer | Mean of `usage.cost_usd`: provider-reported tokens × configured prices, all calls of the answer, retries included. |
| latency | p50 / p95 of end-to-end time per answer. |

## 5. Run optimize

```bash
optimize --eval eval/scenarios.jsonl --min-quality 0.8 --budget-usd 5 [--judge MODEL_ID] [--screen 6] [--screen-only]
#  -> config/selected.yaml   the model and fallbacks for each step
#  -> reports/optimize.csv   every combination tried: quality, accuracy, hallucination rate,
#                            cost per answer, p50/p95 latency, search spend so far
#  -> reports/optimize_answers.jsonl   every answer behind those scores
# docker: docker compose run --rm api optimize --eval eval/scenarios.jsonl --min-quality 0.8 --budget-usd 5
```

**How the search works.** Steps are `analyze`, `draft` and `verify` (optional, so
"none" is also an option). Trying every combination costs `models³`; instead:

1. Evaluate the strongest combination (the most expensive model on every step):
   first on a small stratified screening set, then on the full set. This gives the
   reference quality and calibrates cost estimates from real token counts.
2. Greedy coordinate descent. Take the step that costs most in the current combination
   and try its cheaper models, cheapest first. Each candidate is screened on the small
   set; only near-passing ones get a full evaluation. The first that meets the bar on
   the full set is kept. Then move on to the next step, and repeat the sweep once if
   anything changed.
3. Pick the cheapest fully evaluated combination that meets the bar. Its fallback chain
   per step prefers models proven in passing combinations.

**How the search's spend is capped**

- A step cache keyed on (step, model, exact input) means combinations sharing a prefix
  never pay twice. It is kept in `data/cache`, so an interrupted search resumes where it
  stopped; `--fresh` starts over. Cost is still attributed to each answer, so cost per answer is real.
- Each evaluation's cost is estimated beforehand and skipped if it would not fit.
- Every call reserves its worst case on a ledger capped at `--budget-usd`, so the
  search cannot overspend even if the estimates are wrong. If the budget cannot cover
  full evaluations, the search decides on screening results and says so in the CSV.

Exit code 0 means the bar was met. Exit code 2 means no combination met it; the best
one found is written anyway, and its `source` line says so.

## 6. API

`POST /v1/plan` takes `{"scenario": "...", "max_cost_usd": 0.05}`. `max_cost_usd` is
optional and capped by the server's per-request limit.

A successful response has `plan`, `not_allowed`, `open_questions` and `usage`, as
specified. It adds three fields:

- `documents_relied_on`: issuer, date, in-force status, and any conflict note
- `warnings`: for example, citations that were removed because they could not be verified
- `usage.models[]`: per-step tokens and cost

Errors come back as `{"error": {"type", "message", "cost_usd"?}}`. `cost_usd` is what a
failed request had already spent.

| status | type | when |
|---|---|---|
| 400 | `invalid_request` | bad body |
| 402 | `request_budget_exceeded` | the next model call could cross this request's cap |
| 429 | `rate_limited` / `overloaded` | every model rate-limited until the deadline, or too many requests in flight (`Retry-After` set) |
| 502 | `upstream_error` | every model in a step's fallback chain failed |
| 503 | `budget_exhausted` / `not_ready` | total budget would be crossed / no documents indexed |
| 504 | `timeout` | request deadline (180 s) reached |

`GET /healthz`, `GET /v1/usage` (spend, tokens, peak per-model rate-window use) and
`GET /v1/config` (selected models, indexed documents) are also available.

**Reliability.** Each model has a client-side sliding-window limiter for RPM and TPM.
Requests reserve worst-case tokens, so 25+ parallel requests never jointly exceed a
limit. Calls get:

- timeouts per model and a deadline per request
- retries with exponential backoff and jitter, honouring `Retry-After`
- a circuit breaker per model
- fallback down the chain on errors, 429s, timeouts or invalid JSON

When every model in a chain is at its limit, the request queues for the first to free
up instead of failing. Identical scenarios are answered from an LRU cache at zero cost.

## 7. Python client

```bash
pip install ./client
```

```python
from compliance_planner_client import PlannerClient, AsyncPlannerClient, BudgetExceededError

with PlannerClient("http://localhost:8000") as c:
    res = c.plan("A research analyst wants to sell a black-box strategy ...", max_cost_usd=0.05)
    print(res.plan[0].citations[0].document, res.usage.cost_usd)
```

The client has typed models, sync and async clients, and typed exceptions:
`InvalidRequestError`, `BudgetExceededError`, `BudgetExhaustedError`,
`RateLimitedError`, `PlannerTimeoutError`, `ServerError` and `PlannerConnectionError`.
It retries 429, 502, 503 and 504, timeouts and connection errors, honouring
`Retry-After`; it never retries budget or validation errors. See
[client/README.md](client/README.md).

## 8. Tests

```bash
pytest -q                          # 51 server tests (offline: synthetic corpus + fake provider)
cd client && pytest -q tests       # 11 client tests
# docker: docker compose run --rm api sh -c "pytest -q tests && cd client && pytest -q tests"
```

The tests cover ingestion (PDF and DOCX pages, metadata, amendment graph), retrieval,
quote verification, and limiter and ledger correctness under parallel threads and tasks.

They also cover the router: retries, fallback on 5xx, 429, timeouts, fatal errors and
bad JSON, budget refusal, and both wire protocols. API tests check the response shape,
30 parallel requests with exact cost and token totals, every error status, fallback and
caching. Eval and optimize tests check scoring, budget-capped search and cache reuse.

**Load test** against a running service:

```bash
planner loadtest --url http://localhost:8000 --n 60 --concurrency 25
```

It prints:

- status counts and p50/p95 latency
- the sum of per-response costs against the ledger
- each model's peak use of its RPM and TPM window against its limits

## 9. Layout

```
planner/
  config.py            models / pipeline / selection / env settings
  llm/                 providers (OpenAI + Anthropic wire formats), ratelimit, budget, router
  corpus/              loader (PDF, DOCX with real page breaks), metadata + amendment graph, BM25 index
  pipeline/            prompts, retrieval, citation verification, the planner
  api/app.py           FastAPI service
  evaluation/          scoring + runner
  optimize/search.py   model search
  devtools/fake_llm.py offline fake provider
client/                pip-installable typed client (+ tests)
config/                models.yaml, models.local.yaml, models.fake.yaml, pipeline.yaml, documents.yaml
eval/scenarios.jsonl   eval set (generated by scripts/make_scenarios.py)
scripts/               make_scenarios.py, fetch_public_corpus.py
docs/WRITEUP.md, .pdf  design write-up
```
