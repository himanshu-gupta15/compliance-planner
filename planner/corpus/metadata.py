"""Extract document metadata (issuer, date, circular number, subject) and the
amendment / supersession graph between documents.

Everything is rule-based and deterministic (no model cost at ingest). Anything
the rules get wrong can be corrected in config/documents.yaml, which wins.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9

_MON = r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DATE_PATTERNS = [
    (re.compile(_MON + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I), ("m", "d", "y")),
    (re.compile(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"\.?,?\s+(\d{4})", re.I), ("d", "m", "y")),
    (re.compile(r"(\d{1,2})[-/.]" + _MON + r"[-/.](\d{4})", re.I), ("d", "m", "y")),
    (re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\b"), ("d", "mnum", "y")),
]

# Circular numbers: SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013, CIR/MRD/DP/09/2012,
# NSE/INVG/67858, SEBI/HO/MRD/DP/CIR/P/2018/62 ...
REF_RE = re.compile(r"\b(?:SEBI/HO/|NSE/|CIR/|MRD/|SEBI/)[A-Za-z0-9_\-]*(?:/[A-Za-z0-9_\-]+){1,8}")

SUPERSEDE_WORDS = re.compile(r"supersed|rescind|repeal|stand[s]? withdrawn|is withdrawn|replac", re.I)
AMEND_WORDS = re.compile(r"amend|modif|partial modification|extend|extension|revis|glide path|"
                         r"in continuation|postpone|defer", re.I)


def all_dates(text: str) -> list[tuple[int, date]]:
    """Every date in `text` as (offset, date), in order of appearance."""
    out = []
    for rx, order in DATE_PATTERNS:
        for m in rx.finditer(text):
            parts = dict(zip(order, m.groups()))
            try:
                mon = int(parts["mnum"]) if "mnum" in parts else MONTHS[parts["m"].lower()[:3]]
                d = date(int(parts["y"]), mon, int(parts["d"]))
            except (KeyError, ValueError):
                continue
            if 1990 <= d.year <= 2100:
                out.append((m.start(), d))
    return sorted(out, key=lambda x: x[0])


def parse_date(text: str) -> date | None:
    """The first date that appears in `text`."""
    ds = all_dates(text)
    return ds[0][1] if ds else None


def norm_ref(ref: str) -> str:
    return re.sub(r"[^a-z0-9]", "", ref.lower())


@dataclass
class DocMeta:
    doc_id: str  # the filename; this is what citations show
    issuer: str | None = None
    date: str | None = None  # ISO
    ref: str | None = None  # its own circular number
    title: str | None = None
    pages: int = 0
    pages_estimated: bool = False
    mentions: list[str] = field(default_factory=list)  # other circular numbers it mentions
    supersedes: list[str] = field(default_factory=list)  # doc_ids
    amends: list[str] = field(default_factory=list)
    superseded_by: list[str] = field(default_factory=list)
    amended_by: list[str] = field(default_factory=list)
    status: str = "in_force"  # in_force | amended | superseded
    notes: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    def label(self) -> str:
        bits = [self.issuer or "?", self.date or "undated"]
        if self.ref:
            bits.append(self.ref)
        return " | ".join(bits)


def extract_meta(doc_id: str, pages: list[str]) -> DocMeta:
    first = "\n".join(pages[:2])[:6000]
    head = first[:2500]
    m = DocMeta(doc_id=doc_id, pages=len(pages))

    sebi = re.search(r"Securities and Exchange Board of India|\bSEBI\b", head, re.I)
    nse = re.search(r"National Stock Exchange|\bNSE\b|NSE Clearing", head, re.I)
    if sebi and nse:
        m.issuer = "NSE" if nse.start() < sebi.start() else "SEBI"
    elif sebi or nse:
        m.issuer = "SEBI" if sebi else "NSE"
    if re.search(r"master circular", head, re.I):
        m.notes = "master circular"

    d = parse_date(head)
    m.date = d.isoformat() if d else None

    refs = [r.rstrip("/.-") for r in REF_RE.findall(first)]
    refs = [r for r in refs if re.search(r"\d", r)]
    if refs:
        m.ref = refs[0]
    full = "\n".join(pages)
    seen = {norm_ref(m.ref)} if m.ref else set()
    for r in REF_RE.findall(full):
        r = r.rstrip("/.-")
        if re.search(r"\d", r) and norm_ref(r) not in seen:
            seen.add(norm_ref(r))
            m.mentions.append(r)

    sub = re.search(r"\b(?:Sub(?:ject)?|Re)\s*[:.\-]\s*(.{10,250}?)(?:\n\n|\n(?=[A-Z0-9]))", first, re.S)
    if sub:
        m.title = re.sub(r"\s+", " ", sub.group(1)).strip()
    else:
        lines = [ln.strip() for ln in head.split("\n") if len(ln.strip()) > 20]
        m.title = lines[0][:200] if lines else doc_id
    return m


def link_documents(metas: dict[str, DocMeta], texts: dict[str, str]) -> None:
    """Find which document amends or supersedes which, from how they cite each other."""
    by_ref = {norm_ref(m.ref): m.doc_id for m in metas.values() if m.ref}

    def resolve_ref(r: str) -> str | None:
        n = norm_ref(r)
        if n in by_ref:
            return by_ref[n]
        for k, v in by_ref.items():  # tolerate truncated / prefixed refs
            if len(n) >= 10 and (k.endswith(n) or n.endswith(k)):
                return v
        return None

    for doc_id, text in texts.items():
        src = metas[doc_id]
        targets: dict[str, str] = {}

        # 1) explicit circular numbers
        for mt in REF_RE.finditer(text):
            tgt = resolve_ref(mt.group(0).rstrip("/.-"))
            if tgt and tgt != doc_id:
                ctx = text[max(0, mt.start() - 300): mt.end() + 300]
                _classify(targets, tgt, ctx)
        # 2) "circular dated February 04, 2025"
        for mt in re.finditer(r"circular[s]?\b[^.\n]{0,150}?dated\s+", text, re.I):
            tail = text[mt.end(): mt.end() + 40]
            d = parse_date(tail)
            if not d:
                continue
            cands = [m for m in metas.values() if m.date == d.isoformat() and m.doc_id != doc_id]
            issuer_hint = "SEBI" if "sebi" in text[max(0, mt.start() - 60): mt.end()].lower() else None
            if issuer_hint:
                cands = [c for c in cands if c.issuer == issuer_hint] or cands
            if len(cands) == 1:
                ctx = text[max(0, mt.start() - 300): mt.end() + 300]
                _classify(targets, cands[0].doc_id, ctx)

        for tgt, rel in targets.items():
            t = metas[tgt]
            if src.date and t.date and src.date < t.date:
                continue  # an older document cannot amend a newer one
            if rel == "supersedes":
                _add(src.supersedes, tgt)
                _add(t.superseded_by, doc_id)
            elif rel == "amends":
                _add(src.amends, tgt)
                _add(t.amended_by, doc_id)
    for m in metas.values():
        recompute_status(m)


def _classify(targets: dict[str, str], tgt: str, ctx: str) -> None:
    if SUPERSEDE_WORDS.search(ctx):
        targets[tgt] = "supersedes"
    elif AMEND_WORDS.search(ctx) and targets.get(tgt) != "supersedes":
        targets[tgt] = "amends"


def _add(lst: list, v: str) -> None:
    if v not in lst:
        lst.append(v)


def recompute_status(m: DocMeta) -> None:
    m.status = "superseded" if m.superseded_by else ("amended" if m.amended_by else "in_force")


def apply_overrides(metas: dict[str, DocMeta], overrides: dict) -> None:
    """config/documents.yaml: {documents: {<filename>: {field: value}}}."""
    for doc_id, fields in (overrides or {}).get("documents", {}).items():
        if doc_id not in metas or not fields:
            continue
        m = metas[doc_id]
        for k, v in fields.items():
            if k in ("supersedes", "amends"):
                for tgt in v or []:
                    if tgt in metas:
                        _add(getattr(m, k), tgt)
                        _add(metas[tgt].superseded_by if k == "supersedes" else metas[tgt].amended_by, doc_id)
            elif hasattr(m, k):
                setattr(m, k, v)
    for m in metas.values():
        if "status" not in (overrides or {}).get("documents", {}).get(m.doc_id, {}):
            recompute_status(m)
