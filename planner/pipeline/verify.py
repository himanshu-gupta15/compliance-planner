"""Turn the drafter's output into cited claims, and check every citation.

Deterministic check (always on, free): a citation must name an evidence id we
actually gave the model, and its quote must occur in that passage (exactly
after normalisation, or as a near-verbatim match that we then replace with the
real source text). This alone removes invented documents, wrong pages and
fabricated quotes.

Model check (the optional `verify` step): whether the quote actually supports
the claim; claims judged unsupported are removed (plan) or turned into open
questions (not-allowed).
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from planner.corpus.index import BM25Index
from planner.pipeline.retrieve import Evidence

MAX_QUOTE_CHARS = 320
FUZZY_MIN = 0.85


def normalize(s: str) -> str:
    s = s.lower()
    s = s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    s = re.sub(r"[\"'`]", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip(" .;:,")


def _squash(s: str) -> str:
    """Letters and digits only: PDF extraction often splits words ("Fronte nd")."""
    return re.sub(r"[^a-z0-9]", "", s.lower())


def find_quote(quote: str, source: str) -> str | None:
    """Return the matching source text for `quote` (exact or near-verbatim), else None.

    Runs on the event loop for every citation, so the near-verbatim search must be cheap:
    one linear pass counts shared words per window, and the expensive character comparison
    runs only on the best few windows."""
    sq = _squash(quote)
    if len(sq) < 8:
        return None
    if sq in _squash(source):
        return quote.strip()
    words = source.split()
    norm = [_squash(w) for w in words]
    q = [w for w in (_squash(w) for w in quote.split()) if w]
    size = len(q)
    if size < 4 or not words:
        return None
    need = Counter(q)
    have: Counter = Counter()
    shared = 0
    scored: list[tuple[int, int]] = []
    for i, w in enumerate(norm):
        if have[w] < need[w]:
            shared += 1
        have[w] += 1
        if i >= size:
            out = norm[i - size]
            have[out] -= 1
            if have[out] < need[out]:
                shared -= 1
        scored.append((shared, max(0, i - size + 1)))
    top = [(n, i) for n, i in sorted(scored, reverse=True)[:4] if n >= 0.6 * size]
    best, span = 0.0, None
    qn = normalize(quote)
    for _, start in top:
        for extra in (-2, 0, 2):
            window = " ".join(words[start: start + max(1, size + extra)])
            r = SequenceMatcher(None, qn, normalize(window), autojunk=False).ratio()
            if r > best:
                best, span = r, window
    return span.strip() if best >= FUZZY_MIN and span else None


@dataclass
class CheckedCitation:
    document: str
    page: int
    quote: str
    evidence: str  # E-label


@dataclass
class Claim:
    kind: str  # plan | not_allowed
    text: str  # step / what
    detail: str  # why / alternative
    citations: list[CheckedCitation] = field(default_factory=list)
    dropped_citations: int = 0


def check_citations(draft: dict, evidence: list[Evidence], index: BM25Index) -> tuple[list[Claim], list[str]]:
    by_label = {e.label: e for e in evidence}
    claims: list[Claim] = []
    warnings: list[str] = []
    for kind, key_a, key_b in (("plan", "step", "why"), ("not_allowed", "what", "alternative")):
        for item in draft.get(kind) or []:
            if not isinstance(item, dict):
                continue
            text = str(item.get(key_a) or "").strip()
            if not text:
                continue
            claim = Claim(kind, text, str(item.get(key_b) or "").strip())
            for cit in item.get("citations") or []:
                if not isinstance(cit, dict):
                    claim.dropped_citations += 1
                    continue
                label = str(cit.get("evidence") or cit.get("id") or "").strip().strip("[]")
                ev = by_label.get(label)
                quote = str(cit.get("quote") or "").strip()
                if not ev or not quote:
                    claim.dropped_citations += 1
                    continue
                c = ev.chunk
                matched = find_quote(quote, c.text)
                page = c.page
                if matched is None:  # chunks overlap; quote may continue on the same page
                    matched = find_quote(quote, index.pages.get(c.doc_id, [""] * c.page)[c.page - 1])
                if matched is None:  # right quote, wrong label: point it at the passage that has it
                    for other in evidence:
                        if other is not ev and (found := find_quote(quote, other.chunk.text)):
                            matched, c, label = found, other.chunk, other.label
                            page = c.page
                            break
                if matched is None:
                    claim.dropped_citations += 1
                    continue
                if len(matched) > MAX_QUOTE_CHARS:
                    matched = matched[:MAX_QUOTE_CHARS].rsplit(" ", 1)[0] + " ..."
                if not any(x.document == c.doc_id and x.page == page and x.quote == matched
                           for x in claim.citations):
                    claim.citations.append(CheckedCitation(c.doc_id, page, matched, label))
            if claim.dropped_citations:
                warnings.append(f"{claim.dropped_citations} citation(s) of \"{text[:60]}\" could not "
                                "be found in the cited passage and were removed")
            claims.append(claim)
    return claims, warnings


def claims_for_verifier(claims: list[Claim], evidence: list[Evidence]) -> tuple[str, dict[str, Claim]]:
    by_label = {e.label: e for e in evidence}
    lines, ids = [], {}
    n = 0
    for cl in claims:
        if not cl.citations:
            continue
        n += 1
        cid = f"C{n}"
        ids[cid] = cl
        claim_text = cl.text if cl.kind == "plan" else f"NOT ALLOWED: {cl.text}"
        lines.append(f"[{cid}] claim: {claim_text}")
        if cl.detail:
            lines.append(f"    reason given: {cl.detail[:300]}")
        for c in cl.citations:
            passage = by_label[c.evidence].chunk.text if c.evidence in by_label else c.quote
            lines.append(f"    passage ({c.document} p.{c.page}): {_window(passage, c.quote)}")
    return "\n".join(lines), ids


def _window(passage: str, quote: str, size: int = 700) -> str:
    i = normalize(passage).find(normalize(quote)[:40])
    if i < 0 or len(passage) <= size:
        return passage[:size]
    start = max(0, i - size // 3)
    return "..." + passage[start:start + size] + "..."
