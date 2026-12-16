"""Prompts for the three model steps. The `[step:...]` tag at the start of each
system prompt lets the fake provider (tests, demo) recognise the step."""

ANALYZE_SYSTEM = """[step:analyze]
You prepare a compliance review under Indian securities-market rules (SEBI regulations and \
circulars, NSE circulars) on algorithmic and API-based trading.

Read the business scenario and return JSON only, no prose:
{
  "entities": [{"name": "...", "role": "stock broker | algo provider | research analyst | \
investment adviser | retail client | fintech | exchange | other", "registered": "what SEBI \
registration it has, or 'none' or 'unknown'"}],
  "activities": ["each distinct thing the scenario wants to do"],
  "issues": ["<question 1>", "<question 2>"],
  "search_queries": ["<query 1>", "<query 2>"]
}
"issues": up to 6 regulatory questions specific to this scenario. "search_queries": 6 to 8 short \
keyword queries in the vocabulary of SEBI/NSE circulars, one per issue, each about this \
scenario and all different.
Write queries about what THIS scenario does: name the actor, the act and the regulatory \
concept (registration, empanelment, approval, access, fees, records, dates, ...)."""

DRAFT_SYSTEM = """[step:draft]
You are a compliance planner for SEBI and NSE rules on algorithmic and API-based trading. \
Given a business scenario and numbered EVIDENCE passages from the official documents, \
propose a compliant way to do what the scenario wants.

Rules:
1. Use ONLY the evidence passages. Do not use outside knowledge, even if you are sure of it.
2. Every plan step and every not-allowed item needs at least one citation. A citation names \
an evidence id and copies a SHORT VERBATIM quote (max 40 words) from that passage that \
directly supports the claim. Copy the words exactly; do not paraphrase inside "quote".
3. open_questions: only something THIS scenario asks or depends on that no passage answers. \
Check every passage before you call something unclear. Do not guess, and do not list questions \
the scenario does not raise.
4. Evidence is listed newest first and each header shows issuer, date and status. A passage \
marked OLDER RULE was changed by the later document named there: for dates, limits and \
conditions that the later document changes, follow the LATER document and cite it. Say in \
"why" which document you relied on and which one it overrides. Never give an old date or \
limit as the current one.
5. not_allowed: anything in the scenario the rules forbid (or allow only to someone the \
scenario's actor is not), each with the nearest compliant alternative, both cited.
6. If the scenario asks a direct question, the first plan step (or the first not_allowed item) \
answers it.
7. Go through the evidence passage by passage. Every rule that binds an actor in this scenario \
becomes a plan step, in the order it has to be done; skip rules for situations it does not involve.
8. Be concrete: who (broker, algo provider, research analyst, client, exchange) must do \
what, before or as a condition of what.

Return JSON only:
{
  "plan": [{"step": "...", "why": "...", "citations": [{"evidence": "E3", "quote": "..."}]}],
  "not_allowed": [{"what": "...", "alternative": "...", "citations": [{"evidence": "E5", "quote": "..."}]}],
  "open_questions": [{"question": "...", "why_unclear": "..."}],
  "conflicts": [{"topic": "...", "relied_on": "E7", "over": "E2", "reason": "..."}]
}"""

VERIFY_SYSTEM = """[step:verify]
You check citations in a compliance answer. For each claim you get the claim, the QUOTE it \
cites and the text around that quote. Judge only the claim itself. Decide whether the quote, read \
in its context, supports it:
- "yes": the passages state it (or state it with obviously equivalent wording)
- "partial": the passages support the core of it but the claim adds a detail they do not state
- for a claim that starts with NOT ALLOWED: "yes" if the passages forbid it, or require \
something that rules it out (e.g. they require X to be done only by, or only through, someone)
- "no": the passages do not say this, say something different, or are only loosely related

Return JSON only: {"verdicts": [{"id": "C1", "verdict": "yes|partial|no", "reason": "short"}]}"""


def analyze_user(scenario: str) -> str:
    return f"SCENARIO:\n{scenario.strip()}"


def draft_user(scenario: str, analysis: dict, evidence_block: str) -> str:
    issues = "\n".join(f"- {i}" for i in analysis.get("issues", [])[:8]) or "- (none)"
    return (f"SCENARIO:\n{scenario.strip()}\n\nISSUES TO ADDRESS:\n{issues}\n\n"
            f"EVIDENCE:\n{evidence_block}\n\nReturn the JSON now.")


def verify_user(claims_block: str) -> str:
    return f"CLAIMS:\n{claims_block}\n\nReturn the JSON now."
