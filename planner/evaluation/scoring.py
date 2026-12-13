"""Scoring one answer against one eval scenario.

Scenario format (one JSON object per line of eval/scenarios.jsonl):
{
  "id": "S01",
  "category": "plan | not_allowed | unsettled | amended",
  "scenario": "...",
  "key_points": [
    {"id": "K1", "section": "plan | not_allowed | open_questions | any",
     "desc": "what a correct answer must say",
     "match": [["empanel"], ["algo provider", "algorithm provider"]]}   # AND of OR-groups
  ],
  "expected_docs": [{"doc": "<substring of filename, circular number or subject>", "why": "..."}]
}

Metrics
- accuracy (key-point recall): share of key points whose terms all appear (each
  OR-group at least once) in the right section of the answer. Deterministic,
  free, reproducible; the terms are written to accept paraphrase.
- doc recall: share of expected documents cited at least once.
- hallucination rate: share of claims (plan steps + not-allowed items) that are
  unsupported: no citation, a quote not found on the cited page, or (with a
  judge model) a citation the judge says does not support the claim. Without a
  judge, "support" falls back to lexical overlap between claim and cited page.
- quality = 0.6 * accuracy + 0.2 * doc recall + 0.2 * (1 - hallucination rate).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from planner.corpus.index import BM25Index, tokenize
from planner.pipeline.verify import find_quote

W_ACC, W_DOC, W_GROUND = 0.6, 0.2, 0.2
LEXICAL_SUPPORT_MIN = 0.25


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
        if not any(_norm(term) in text for term in group):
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
    doc_recall: float
    claims: list[ClaimCheck] = field(default_factory=list)
    missed_key_points: list[str] = field(default_factory=list)
    missed_docs: list[str] = field(default_factory=list)
    unresolved_docs: list[str] = field(default_factory=list)

    @property
    def unsupported(self) -> int:
        return sum(1 for c in self.claims if not c.supported)

    @property
    def hallucination_rate(self) -> float:
        return self.unsupported / len(self.claims) if self.claims else 0.0

    @property
    def quality(self) -> float:
        return W_ACC * self.accuracy + W_DOC * self.doc_recall + W_GROUND * (1 - self.hallucination_rate)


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


def lexical_support(claim: str, citations: list[dict], index: BM25Index) -> bool:
    ct = set(tokenize(claim))
    if not ct:
        return True
    page_toks: set[str] = set()
    for c in citations:
        pages = index.pages.get(c["document"], [])
        page_toks |= set(tokenize(c.get("quote", "") + " " + (pages[c["page"] - 1] if pages else "")))
    return len(ct & page_toks) / len(ct) >= LEXICAL_SUPPORT_MIN


def score_answer(scn: dict, answer: dict, index: BM25Index, judge_verdicts: dict[int, bool] | None = None
                 ) -> AnswerScore:
    texts = section_texts(answer)
    kps = scn.get("key_points", [])
    missed = [kp.get("id", kp.get("desc", "?")) for kp in kps if not key_point_hit(kp, texts)]
    acc = 1 - len(missed) / len(kps) if kps else 1.0

    cited = {c.get("document") for k in ("plan", "not_allowed") for it in answer.get(k, [])
             for c in it.get("citations", [])}
    found, missed_docs, unresolved = 0, [], []
    for ed in scn.get("expected_docs", []):
        ids = resolve_doc(ed["doc"], index)
        if not ids:
            unresolved.append(ed["doc"])
            continue
        if cited & set(ids):
            found += 1
        else:
            missed_docs.append(ed["doc"])
    denom = found + len(missed_docs)
    doc_recall = found / denom if denom else 1.0

    claims = []
    for i, (item, claim, good, chk) in enumerate(deterministic_claim_checks(answer, index)):
        if chk.supported:
            if judge_verdicts is not None and i in judge_verdicts:
                if not judge_verdicts[i]:
                    chk = ClaimCheck(chk.kind, claim, False, "judge: citation does not support claim")
            elif not lexical_support(claim, good, index):
                chk = ClaimCheck(chk.kind, claim, False, "lexical: claim not reflected in cited page")
        claims.append(chk)
    return AnswerScore(acc, doc_recall, claims, missed, missed_docs, unresolved)
