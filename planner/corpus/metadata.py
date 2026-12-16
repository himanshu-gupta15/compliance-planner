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

# Circular numbers as they appear in real documents: SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013,
# "CIR/MRD/DP/ 09 /2012" (stray spaces), NSE/INVG/67858, HO/38/12/11(1)2026-MIRSD-POD/I/4360/2026.
REF_RE = re.compile(r"\b(?:SEBI|NSE|CIR|MRD|HO)(?:\s?/\s?[A-Za-z0-9_()\-]+){2,9}")

# Words that decide how one document changes another, looked for in the sentence citing it.
SUPERSEDE_WORDS = re.compile(r"supersed|rescind|repeal|stands? withdrawn|is withdrawn|"
                             r"replaces (?:the )?(?:earlier|previous|existing)", re.I)
PARTIAL_WORDS = re.compile(r"relevant provision|paragraph|para\b|partial|modif|no information has been rescinded", re.I)
AMEND_WORDS = re.compile(r"amend|modif|extend|extension|revis|glide path|postpone|defer|corrigendum|"
                         r"shall be replaced|compil", re.I)
# A number or date right after these words belongs to a document being cited, not to this one.
CITING = re.compile(r"(?:vide|circulars?|circular (?:ref\.? ?)?no\.?|ref\.? ?no\.?|as per|under|reference to|"
                    r"dated|see|read with)[\s:.]*$", re.I)
OWN_LABEL = re.compile(r"(?:download ref no|^\s*(?:master )?circular)\s*[:.]?\s*$", re.I | re.M)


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


def clean_ref(r: str) -> str:
    return re.sub(r"\s*/\s*", "/", r).rstrip("/.-")


def _is_ref(r: str) -> bool:
    """A circular number ends in digits ("SEBI / stock exchanges" is prose)."""
    return bool(re.search(r"\d{2,}$", clean_ref(r)))


def _own(text: str, pos: int) -> bool:
    before = text[max(0, pos - 40): pos]
    return bool(OWN_LABEL.search(before)) or not CITING.search(before)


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

    sub = re.search(r"\bSub(?:ject)?\s*[:.\-]\s*", first)
    letterhead = first[: sub.start()] if sub else first[:700]
    m.ref = next((clean_ref(x.group(0)) for x in REF_RE.finditer(letterhead)
                  if _is_ref(x.group(0)) and _own(letterhead, x.start())), None)
    own_date = next((d for pos, d in all_dates(letterhead) if _own(letterhead, pos)), None)
    m.date = own_date.isoformat() if own_date else None

    seen = {norm_ref(m.ref)} if m.ref else set()
    for x in REF_RE.finditer("\n".join(pages)):
        r = clean_ref(x.group(0))
        if _is_ref(r) and norm_ref(r) not in seen:
            seen.add(norm_ref(r))
            m.mentions.append(r)

    if sub:
        # the subject may wrap over lines; it ends at a blank line, a numbered paragraph or the body
        tail = first[sub.end(): sub.end() + 400]
        end = re.search(r"\n\s*(?:\n|1\s*\.|This is|Dear|To,|SEBI,|In )", tail)
        m.title = re.sub(r"\s+", " ", tail[: end.start()] if end else tail[:200]).strip()[:250]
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
        # circulars get cited with parts missing (NSE drops "/CIR" from SEBI's number):
        # accept the same issuer prefix and the same last two parts, if unique
        parts = clean_ref(r).split("/")
        if len(parts) >= 3 and len(parts[-1]) >= 4:
            tail, head = norm_ref("/".join(parts[-2:])), norm_ref(parts[0])
            hits = {v for k, v in by_ref.items() if k.startswith(head) and k.endswith(tail)}
            if len(hits) == 1:
                return hits.pop()
        return None

    for doc_id, text in texts.items():
        src = metas[doc_id]
        targets: dict[str, str] = {}

        # 1) explicit circular numbers
        for mt in REF_RE.finditer(text):
            tgt = resolve_ref(mt.group(0)) if _is_ref(mt.group(0)) else None
            if tgt and tgt != doc_id:
                _classify(targets, tgt, _sentence(text, mt.start(), mt.end()))
        # 2) "... circular ... dated February 04, 2025"
        for mt in re.finditer(r"circular[s]?\b[^.\n]{0,150}?\s?dated\s+", text, re.I):
            ds = all_dates(text[mt.end(): mt.end() + 40])
            if not ds or ds[0][0] > 3:
                continue
            iso = ds[0][1].isoformat()
            cands = [m for m in metas.values() if m.date == iso and m.doc_id != doc_id]
            if "sebi" in text[max(0, mt.start() - 60): mt.end()].lower():
                cands = [c for c in cands if c.issuer == "SEBI"]
            if len(cands) == 1:
                _classify(targets, cands[0].doc_id, _sentence(text, mt.start(), mt.end() + 40))

        for tgt, rel in targets.items():
            t = metas[tgt]
            if not src.date or not t.date or src.date <= t.date:
                continue  # only a later document can change an earlier one
            if rel == "supersedes":
                _add(src.supersedes, tgt)
                _add(t.superseded_by, doc_id)
            elif rel == "amends":
                _add(src.amends, tgt)
                _add(t.amended_by, doc_id)
    for m in metas.values():
        recompute_status(m)


def _sentence(text: str, start: int, end: int, reach: int = 350) -> str:
    """The sentence around text[start:end] ("no.", "Ref." and "vs." do not end one)."""
    left = text[max(0, start - reach): start]
    cut = [m.end() for m in re.finditer(r"(?<!\bno)(?<!\bRef)(?<!\bref)[.;]\s+(?=[A-Z0-9(])", left)]
    right = text[end: end + reach]
    stop = re.search(r"(?<!\bno)(?<!\bRef)(?<!\bref)[.;]\s+(?=[A-Z0-9(])", right)
    return left[cut[-1] if cut else 0:] + text[start:end] + (right[: stop.start()] if stop else right)


def _classify(targets: dict[str, str], tgt: str, sentence: str) -> None:
    if SUPERSEDE_WORDS.search(sentence) and not PARTIAL_WORDS.search(sentence):
        targets[tgt] = "supersedes"
    elif (AMEND_WORDS.search(sentence) or SUPERSEDE_WORDS.search(sentence)) and targets.get(tgt) != "supersedes":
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
