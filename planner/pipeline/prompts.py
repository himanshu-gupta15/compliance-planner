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
  "issues": ["up to 8 precise regulatory questions this scenario raises"],
  "search_queries": ["6 to 10 short keyword queries in the vocabulary of SEBI/NSE circulars"]
}
Good search queries name the regulatory concept, e.g. "empanelment of algo provider with \
exchange", "black box algo research analyst registration", "unique API key static IP \
whitelisting", "orders per second threshold registration of algo", "kill switch broker", \
"client consent algo order tagging", "extension of implementation timeline"."""

DRAFT_SYSTEM = """[step:draft]
You are a compliance planner for SEBI and NSE rules on algorithmic and API-based trading. \
Given a business scenario and numbered EVIDENCE passages from the official documents, \
propose a compliant way to do what the scenario wants.

Rules:
1. Use ONLY the evidence passages. Do not use outside knowledge, even if you are sure of it.
2. Every plan step and every not-allowed item needs at least one citation. A citation names \
an evidence id and copies a SHORT VERBATIM quote (max 40 words) from that passage that \
directly supports the claim. Copy the words exactly; do not paraphrase inside "quote".
3. If something matters to the scenario but the evidence does not settle it, put it in \
open_questions and say why it is unclear. Do not guess. Missing thresholds, entity types \
the rules do not mention, and dates not in the evidence are typical open questions.
4. Each evidence header shows issuer, date and status. When documents conflict, or a later \
document amends, extends or supersedes an earlier one, follow the later document that is in \
force, cite it, and say in "why" which document you relied on and which one it overrides.
5. not_allowed: anything in the scenario the rules forbid (or allow only to someone the \
scenario's actor is not), each with the nearest compliant alternative, both cited.
6. Be concrete: who (broker, algo provider, research analyst, client, exchange) must do \
what, before or as a condition of what.

Return JSON only:
{
  "plan": [{"step": "...", "why": "...", "citations": [{"evidence": "E3", "quote": "..."}]}],
  "not_allowed": [{"what": "...", "alternative": "...", "citations": [{"evidence": "E5", "quote": "..."}]}],
  "open_questions": [{"question": "...", "why_unclear": "..."}],
  "conflicts": [{"topic": "...", "relied_on": "E7", "over": "E2", "reason": "..."}]
}"""

VERIFY_SYSTEM = """[step:verify]
You check citations in a compliance answer. For each claim you get the claim and the \
passages it cites. Decide whether the passages, read on their own, support the claim:
- "yes": the passages state it (or state it with obviously equivalent wording)
- "partial": the passages support the core of it but the claim adds a detail they do not state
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
