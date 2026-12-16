"""Multi-query retrieval with in-force awareness.

1. Run BM25 for the scenario itself and for each query from the analyze step.
2. Fuse the ranked lists with reciprocal-rank fusion (robust to score scales).
3. Down-weight chunks of superseded documents (they are still eligible: the
   drafter may need to see the old rule to explain what changed).
4. Supersession expansion: for a hit in an amended/superseded document, pull the
   best-matching chunk of the document that amended/superseded it.
5. Keep the top chunks within a character budget; label them E1..En.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from planner.config import RetrievalConfig
from planner.corpus.index import BM25Index, Chunk

STATUS_WEIGHT = {"in_force": 1.0, "amended": 0.9, "superseded": 0.6}


@dataclass
class Evidence:
    label: str  # E1, E2, ...
    chunk: Chunk


def retrieve(index: BM25Index, scenario: str, queries: list[str], cfg: RetrievalConfig) -> list[Evidence]:
    weighted = [(scenario, 1.5)] + [(q, 1.0) for q in queries if isinstance(q, str) and q.strip()][:12]
    # Core obligations that nearly every algo scenario touches but users rarely mention. They
    # also keep retrieval usable when a small analyze model writes poor queries.
    weighted += [(q, 0.7) for q in cfg.standing_queries]
    fused: dict[int, float] = defaultdict(float)
    best_query_for: dict[int, str] = {}
    for q, weight in weighted:
        for rank, (ci, _s) in enumerate(index.search(q, cfg.per_query_k)):
            fused[ci] += weight / (cfg.rrf_k + rank)
            best_query_for.setdefault(ci, q)

    for ci in list(fused):
        meta = index.docs.get(index.chunks[ci].doc_id)
        fused[ci] *= STATUS_WEIGHT.get(meta.status if meta else "in_force", 1.0)

    ranked = sorted(fused.items(), key=lambda x: -x[1])
    chosen: list[int] = []
    budget = cfg.max_evidence_chars
    for ci, _ in ranked:
        if len(chosen) >= cfg.top_k:
            break
        c = index.chunks[ci]
        if len(c.text) > budget:
            continue
        chosen.append(ci)
        budget -= len(c.text)
        if cfg.supersession_expansion:
            meta = index.docs.get(c.doc_id)
            for newer in (meta.superseded_by + meta.amended_by) if meta else []:
                if len(chosen) >= cfg.top_k:
                    break
                extra = _best_in_doc(index, newer, best_query_for.get(ci, scenario), exclude=set(chosen),
                                     older=meta)
                if extra is not None and len(index.chunks[extra].text) <= budget:
                    chosen.append(extra)
                    budget -= len(index.chunks[extra].text)

    # Newest document first (undated last), pages in reading order: models lean on what they
    # read first, so the rule in force must come before the one it changed.
    def date_of(ci):
        m = index.docs.get(index.chunks[ci].doc_id)
        return (m.date or "") if m else ""

    chosen.sort(key=lambda ci: (index.chunks[ci].doc_id, index.chunks[ci].page, ci))
    chosen.sort(key=date_of, reverse=True)
    return [Evidence(f"E{i}", index.chunks[ci]) for i, ci in enumerate(chosen, 1)]


def _best_in_doc(index: BM25Index, doc_id: str, query: str, exclude: set[int], older=None) -> int | None:
    """Best chunk of `doc_id` for `query`; if none matches, the chunk where it refers to
    the older document (the amending clause), else its first chunk."""
    for ci, _ in index.search(query, 300):
        if index.chunks[ci].doc_id == doc_id and ci not in exclude:
            return ci
    in_doc = [i for i, c in enumerate(index.chunks) if c.doc_id == doc_id and i not in exclude]
    if older is not None:
        needles = [x for x in (older.ref, older.doc_id) if x]
        for i in in_doc:
            if any(n.lower() in index.chunks[i].text.lower() for n in needles):
                return i
    return in_doc[0] if in_doc else None


def evidence_block(index: BM25Index, evidence: list[Evidence]) -> str:
    parts = []
    for e in evidence:
        c = e.chunk
        m = index.docs.get(c.doc_id)
        status = "in force"
        if m and m.status != "in_force":
            newer = [index.docs[d] for d in (m.superseded_by or m.amended_by) if d in index.docs]
            changes = "; ".join(f"{n.issuer or ''} {n.date or ''} \"{(n.title or n.doc_id)[:90]}\"" for n in newer)
            status = f"OLDER RULE, {m.status} by: {changes}"
        hdr = (f"[{e.label}] document: {c.doc_id} | page {c.page} | "
               f"{(m.issuer or '?') if m else '?'} | dated {(m.date or 'unknown') if m else 'unknown'} | {status}")
        if m and m.title:
            hdr += f"\nsubject: {m.title[:160]}"
        parts.append(f"{hdr}\n{c.text}")
    return "\n\n".join(parts)
