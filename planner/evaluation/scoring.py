"""Scoring one answer against one eval scenario.

Scenario format (one JSON object per line of eval/scenarios.jsonl, see scripts/make_scenarios.py):
{
  "id": "S01", "category": "plan | not_allowed | unsettled | amended", "scenario": "...",
  "key_points": [
    {"id": "K1", "section": "plan | not_allowed | open_questions | any", "desc": "...",
     "match": [["empanel"], ["algo provider", "vendor"]],            # AND of OR-groups
     "citations": [{"doc": "2025/0000013", "page": 3, "quote": "..."}]}  # any one of these
  ]
}

Metrics
- accuracy: share of key points whose term groups all occur (at the start of a word) in the
  right section of the answer. Deterministic and free.
- citation recall: share of key points with gold citations for which the answer cites at least
  one of the documents that state the rule.
- hallucination rate: unsupported claims / claims (plan steps + not-allowed items). A claim is
  unsupported if it has no citation, if its quote is not on the cited page, or if the citation
  does not say what is claimed. The last is decided by a judge model, or without one by word
  overlap between the claim and the text around the quote.
- quality = 0.6 accuracy + 0.2 citation recall + 0.2 grounding, where grounding is
  1 - hallucination rate, and 0 for an answer with no claims where claims were expected.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from planner.corpus.index import BM25Index, tokenize
from planner.pipeline.verify import find_quote

W_ACC, W_CITE, W_GROUND = 0.6, 0.2, 0.2
LEXICAL_SUPPORT_MIN = 0.4
SUPPORT_WINDOW_CHARS = 400


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().replace("-", " "))


def section_texts(answer: dict) -> dict[str, str]:
    plan = " ".join(f"{p.get('step', '')} {p.get('why', '')}" for p in answer.get("plan", []))
    na = " ".join(f"{n.get('what', '')} {n.get('alternative', '')}" for n in answer.get("not_allowed", []))
    oq = " ".join(f"{q.get('question', '')} {q.get('why_unclear', '')}" for q in answer.get("open_questions", []))
    t = {"plan": _norm(plan), "not_allowed": _norm(na), "open_questions": _norm(oq)}
    t["any"] = " ".join(t.values())
    return t


def key_point_hit(kp: dict, texts: dict[str, str]) -> bool:
    section = kp.get("section", "any")
    text = texts.get(section, texts["any"])
    if section == "not_allowed" and not text.strip():
        return False
    for group in kp.get("match", []):
        if not any(re.search(r"(?<![a-z0-9])" + re.escape(_norm(term)), text) for term in group):
            return False
    return True


def resolve_doc(pattern: str, index: BM25Index) -> list[str]:
    p = _norm(pattern)
    out = []
    for m in index.docs.values():
        hay = _norm(" ".join(filter(None, [m.doc_id, m.ref or "", m.title or ""])))
        if p in hay:
            out.append(m.doc_id)
    return out


@dataclass
class ClaimCheck:
    kind: str
    text: str
    supported: bool
    reason: str


@dataclass
class AnswerScore:
    accuracy: float
    citation_recall: float
    claims: list[ClaimCheck] = field(default_factory=list)
    missed_key_points: list[str] = field(default_factory=list)
    missed_citations: list[str] = field(default_factory=list)
    unresolved_docs: list[str] = field(default_factory=list)
    claims_expected: bool = False

    @property
    def unsupported(self) -> int:
        return sum(1 for c in self.claims if not c.supported)

    @property
    def hallucination_rate(self) -> float:
        return self.unsupported / len(self.claims) if self.claims else 0.0

    @property
    def grounding(self) -> float:
        if not self.claims and self.claims_expected:
            return 0.0  # saying nothing must not score as "no hallucinations"
        return 1 - self.hallucination_rate

    @property
    def quality(self) -> float:
        return W_ACC * self.accuracy + W_CITE * self.citation_recall + W_GROUND * self.grounding


def deterministic_claim_checks(answer: dict, index: BM25Index) -> list[tuple[dict, str, list[dict], ClaimCheck]]:
    """Re-check every citation against the raw page text (independent of the pipeline)."""
    out = []
    for kind, a, b in (("plan", "step", "why"), ("not_allowed", "what", "alternative")):
        for item in answer.get(kind, []):
            claim = f"{item.get(a, '')}. {item.get(b, '')}"
            good = []
            for c in item.get("citations", []):
                pages = index.pages.get(c.get("document", ""))
                p = c.get("page", 0)
                if not pages or not (1 <= p <= len(pages)):
                    continue
                if find_quote(c.get("quote", ""), pages[p - 1]) is not None:
                    good.append(c)
            if not item.get("citations"):
                chk = ClaimCheck(kind, claim, False, "no citation")
            elif not good:
                chk = ClaimCheck(kind, claim, False, "quote not found on cited page")
            else:
                chk = ClaimCheck(kind, claim, True, "quote verified")
            out.append((item, claim, good, chk))
    return out


def lexical_support(item: dict, citations: list[dict], index: BM25Index) -> bool:
    """Do the claim's words occur around the quote? Crude: used only without a judge."""
    claim = set(tokenize(item.get("step") or item.get("what") or ""))
    if not claim:
        return True
    near: set[str] = set()
    for c in citations:
        page = " ".join(index.pages[c["document"]][c["page"] - 1].split())
        at = max(0, page.lower().find(" ".join(c["quote"].lower().split())[:40]))
        near |= set(tokenize(page[max(0, at - SUPPORT_WINDOW_CHARS): at + len(c["quote"]) + SUPPORT_WINDOW_CHARS]))
    return len(claim & near) / len(claim) >= LEXICAL_SUPPORT_MIN


def score_answer(scn: dict, answer: dict, index: BM25Index, judge_verdicts: dict[int, bool] | None = None
                 ) -> AnswerScore:
    texts = section_texts(answer)
    kps = scn.get("key_points", [])
    missed = [kp["id"] for kp in kps if not key_point_hit(kp, texts)]
    acc = 1 - len(missed) / len(kps) if kps else 1.0

    cited = {c.get("document") for k in ("plan", "not_allowed") for it in answer.get(k, [])
             for c in it.get("citations", [])}
    n_cite, missed_cites, unresolved = 0, [], []
    for kp in kps:
        if not kp.get("citations"):
            continue
        docs = {d for c in kp["citations"] for d in resolve_doc(c["doc"], index)}
        if not docs:
            unresolved.append(kp["id"])
            continue
        n_cite += 1
        if not cited & docs:
            missed_cites.append(kp["id"])
    recall = 1 - len(missed_cites) / n_cite if n_cite else 1.0

    claims = []
    for i, (item, claim, good, chk) in enumerate(deterministic_claim_checks(answer, index)):
        if chk.supported:
            if judge_verdicts is not None and i in judge_verdicts:
                if not judge_verdicts[i]:
                    chk = ClaimCheck(chk.kind, claim, False, "judge: citation does not support claim")
            elif not lexical_support(item, good, index):
                chk = ClaimCheck(chk.kind, claim, False, "lexical: claim not reflected around the quote")
        claims.append(chk)
    return AnswerScore(acc, recall, claims, missed, missed_cites, unresolved, claims_expected=n_cite > 0)
