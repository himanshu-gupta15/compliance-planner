"""Load PDF and Word documents into page-numbered text.

PDF pages are real pages. Word files have no fixed pagination; we use the page
breaks Word itself stored on its last render (`w:lastRenderedPageBreak`) plus
explicit page breaks, which reproduce the page numbers a reader sees when they
open the file. Files never rendered by Word have no such markers; then pages
are approximated by length and the document is flagged `pages_estimated`.
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

SUPPORTED = {".pdf", ".docx", ".doc"}
APPROX_CHARS_PER_PAGE = 3500


@dataclass
class LoadedDoc:
    filename: str
    pages: list[str]  # pages[0] is page 1
    pages_estimated: bool = False
    warnings: list[str] = field(default_factory=list)


def clean_text(t: str) -> str:
    t = t.replace(" ", " ").replace("​", "")
    t = re.sub(r"(\w)-\n(\w)", r"\1\2", t)          # de-hyphenate line breaks
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def load_pdf(path: Path) -> LoadedDoc:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages, warnings = [], []
    for i, page in enumerate(reader.pages, 1):
        try:
            pages.append(clean_text(page.extract_text() or ""))
        except Exception as e:  # a broken page must not lose the whole document
            warnings.append(f"page {i}: {e!r}")
            pages.append("")
    if pages and sum(len(p) for p in pages) < 50 * len(pages):
        warnings.append("very little text extracted: the PDF may be scanned (needs OCR)")
    return LoadedDoc(path.name, pages, warnings=warnings)


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_blocks(doc):
    """Yield ('text', str) and ('break', None) in document order, tables included."""
    body = doc.element.body
    for child in body.iterchildren():
        if child.tag == _W + "p":
            yield from _para_parts(child)
        elif child.tag == _W + "tbl":
            for row in child.iter(_W + "tr"):
                cells = []
                for cell in row.iter(_W + "tc"):
                    cell_text = []
                    for p in cell.iter(_W + "p"):
                        for kind, val in _para_parts(p):
                            if kind == "text":
                                cell_text.append(val)
                    cells.append(" ".join(t for t in cell_text if t).strip())
                yield ("text", " | ".join(c for c in cells if c))


def _para_parts(p):
    buf = []
    for el in p.iter():
        tag = el.tag
        if tag == _W + "lastRenderedPageBreak" or (tag == _W + "br" and el.get(_W + "type") == "page"):
            if buf:
                yield ("text", "".join(buf))
                buf = []
            yield ("break", None)
        elif tag == _W + "t" and el.text:
            buf.append(el.text)
        elif tag == _W + "tab":
            buf.append(" ")
    yield ("text", "".join(buf))


def load_docx(path: Path) -> LoadedDoc:
    import docx

    d = docx.Document(str(path))
    pages: list[list[str]] = [[]]
    saw_break = False
    for kind, val in _docx_blocks(d):
        if kind == "break":
            saw_break = True
            if any(s.strip() for s in pages[-1]):  # ignore a break at the very top
                pages.append([])
        else:
            pages[-1].append(val)
    texts = [clean_text("\n".join(p)) for p in pages]
    if saw_break:
        return LoadedDoc(path.name, texts)
    full = texts[0]
    approx = _split_by_length(full, APPROX_CHARS_PER_PAGE)
    return LoadedDoc(path.name, approx, pages_estimated=True,
                     warnings=["no page markers in .docx: page numbers are approximate"])


def _split_by_length(text: str, n: int) -> list[str]:
    paras = text.split("\n")
    pages, cur = [], ""
    for p in paras:
        if cur and len(cur) + len(p) > n:
            pages.append(cur.strip())
            cur = ""
        cur += p + "\n"
    if cur.strip():
        pages.append(cur.strip())
    return pages or [""]


def load_doc_legacy(path: Path) -> LoadedDoc:
    """Old binary .doc: convert with LibreOffice if it is installed."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError(f"{path.name}: .doc needs LibreOffice (soffice) to convert; "
                           "save it as .docx or .pdf instead")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(path)],
                       check=True, capture_output=True, timeout=180)
        pdf = Path(tmp) / (path.stem + ".pdf")
        loaded = load_pdf(pdf)
    loaded.filename = path.name
    return loaded


def load_document(path: Path) -> LoadedDoc:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return load_pdf(path)
    if ext == ".docx":
        return load_docx(path)
    if ext == ".doc":
        return load_doc_legacy(path)
    raise ValueError(f"unsupported file type: {path.name}")
