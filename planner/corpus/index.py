"""Chunking and a BM25 index over page-aware chunks.

Chunks never cross a page boundary, so every chunk maps to exactly one
(document, page) pair, which is what a citation needs. Retrieval is lexical
(BM25): regulatory text is full of exact terms (\"black box\", \"static IP\",
\"empanelment\", circular numbers) where lexical matching is strong, it costs
nothing per query, and it needs no embedding model in the configuration.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from planner.corpus.metadata import DocMeta

STOPWORDS = set("""a an and are as at be been being but by can could did do does for from had has have
having he her his how i if in into is it its itself may me might more most must my no nor not of on
once only or other our out over own same shall she should so some such than that the their them then
there these they this those through to too under until up upon very was we were what when where which
while who whom why will with would you your also any each per via""".split())

SYNONYMS = {  # light domain expansion; applied to queries only
    "api": ["application", "programming", "interface"],
    "algo": ["algorithmic", "algorithm"],
    "algos": ["algorithmic", "algorithm"],
    "ra": ["research", "analyst"],
    "ops": ["orders", "second"],
    "ip": ["static"],
    "broker": ["stock", "member"],
    "vendor": ["provider"],
    "fintech": ["third", "party", "provider"],
    "retail": ["investor"],
}


def stem(tok: str) -> str:
    for suf in ("ations", "ation", "ings", "ing", "ies", "ers", "er", "ed", "es", "s"):
        if tok.endswith(suf) and len(tok) - len(suf) >= 4:
            return tok[: -len(suf)] + ("y" if suf == "ies" else "")
    return tok


def tokenize(text: str) -> list[str]:
    return [stem(t) for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOPWORDS and len(t) > 1]


def query_tokens(text: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for t in toks:
        if t in STOPWORDS or len(t) < 2:
            continue
        out.append(stem(t))
        out.extend(stem(s) for s in SYNONYMS.get(t, []))
    return out


@dataclass
class Chunk:
    id: str
    doc_id: str
    page: int
    text: str


def chunk_pages(doc_id: str, pages: list[str], target_chars: int = 1100,
                overlap_chars: int = 200) -> list[Chunk]:
    chunks: list[Chunk] = []
    for pno, page in enumerate(pages, 1):
        if not page.strip():
            continue
        paras = [p.strip() for p in re.split(r"\n(?=\S)", page) if p.strip()]
        cur = ""
        for para in paras:
            while len(para) > target_chars * 1.5:  # very long paragraph: split on sentences
                cut = para.rfind(". ", 0, target_chars)
                cut = cut + 1 if cut > target_chars // 3 else target_chars
                pieces, para = para[:cut], para[cut:].strip()
                cur = _emit(chunks, doc_id, pno, cur, pieces, target_chars, overlap_chars)
            cur = _emit(chunks, doc_id, pno, cur, para, target_chars, overlap_chars)
        if cur.strip():
            chunks.append(Chunk(f"{doc_id}#p{pno}.{len(chunks)}", doc_id, pno, cur.strip()))
    return chunks


def _emit(chunks, doc_id, pno, cur, para, target, overlap):
    if cur and len(cur) + len(para) + 1 > target:
        chunks.append(Chunk(f"{doc_id}#p{pno}.{len(chunks)}", doc_id, pno, cur.strip()))
        tail = cur[-overlap:]
        sp = tail.find(" ")
        cur = (tail[sp + 1:] if sp >= 0 else tail) + "\n"
    return cur + para + "\n"


class BM25Index:
    def __init__(self, chunks: list[Chunk], docs: dict[str, DocMeta], pages: dict[str, list[str]],
                 k1: float = 1.4, b: float = 0.75):
        self.chunks = chunks
        self.docs = docs
        self.pages = pages  # full page text, used to verify quotes
        self.k1, self.b = k1, b
        self._postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self._len: list[int] = []
        for i, c in enumerate(chunks):
            meta = docs.get(c.doc_id)
            header = f"{meta.title or ''} {meta.ref or ''}" if meta else ""
            toks = tokenize(c.text + " " + header)  # contextual header: doc subject helps ranking
            self._len.append(len(toks))
            for t, n in Counter(toks).items():
                self._postings[t].append((i, n))
        self._avg = (sum(self._len) / len(self._len)) if self._len else 1.0
        n = len(chunks)
        self._idf = {t: math.log(1 + (n - len(p) + 0.5) / (len(p) + 0.5)) for t, p in self._postings.items()}

    def search(self, query: str, k: int = 10) -> list[tuple[int, float]]:
        scores: dict[int, float] = defaultdict(float)
        for t, qn in Counter(query_tokens(query)).items():
            idf = self._idf.get(t)
            if idf is None:
                continue
            for i, tf in self._postings[t]:
                denom = tf + self.k1 * (1 - self.b + self.b * self._len[i] / self._avg)
                scores[i] += idf * tf * (self.k1 + 1) / denom * (1 + 0.3 * (qn - 1))
        return sorted(scores.items(), key=lambda x: -x[1])[:k]

    # ------------------------------------------------------------------ persistence

    def save(self, index_dir: Path) -> None:
        index_dir.mkdir(parents=True, exist_ok=True)
        (index_dir / "chunks.json").write_text(json.dumps([asdict(c) for c in self.chunks]))
        (index_dir / "docs.json").write_text(json.dumps({k: v.to_dict() for k, v in self.docs.items()}, indent=1))
        (index_dir / "pages.json").write_text(json.dumps(self.pages))

    @classmethod
    def load(cls, index_dir: Path) -> "BM25Index":
        chunks = [Chunk(**c) for c in json.loads((index_dir / "chunks.json").read_text())]
        docs = {k: DocMeta(**v) for k, v in json.loads((index_dir / "docs.json").read_text()).items()}
        pages = json.loads((index_dir / "pages.json").read_text())
        return cls(chunks, docs, pages)

    @staticmethod
    def exists(index_dir: Path) -> bool:
        return all((index_dir / f).exists() for f in ("chunks.json", "docs.json", "pages.json"))
