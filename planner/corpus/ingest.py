"""Build the index: load every document, extract metadata, link amendments,
chunk, and save to the index directory."""
from __future__ import annotations

import logging
import zipfile
from pathlib import Path

import yaml

from planner.corpus.index import BM25Index, chunk_pages
from planner.corpus.loader import SUPPORTED, load_document
from planner.corpus.metadata import DocMeta, apply_overrides, extract_meta, link_documents

log = logging.getLogger(__name__)


def unpack_zips(docs_dir: Path) -> None:
    """Accept the zip from HR as-is: extract any .zip in the docs folder."""
    for z in docs_dir.glob("*.zip"):
        with zipfile.ZipFile(z) as zf:
            for member in zf.namelist():
                name = Path(member).name
                if not name or name.startswith(".") or "__MACOSX" in member:
                    continue
                if Path(name).suffix.lower() in SUPPORTED and not (docs_dir / name).exists():
                    (docs_dir / name).write_bytes(zf.read(member))


def build_index(docs_dir: Path, index_dir: Path, overrides_path: Path | None = None) -> BM25Index:
    unpack_zips(docs_dir)
    files = sorted(p for p in docs_dir.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED
                   and not p.name.startswith(("~$", ".")))
    if not files:
        raise FileNotFoundError(f"no .pdf/.docx documents in {docs_dir}")
    metas: dict[str, DocMeta] = {}
    pages: dict[str, list[str]] = {}
    for f in files:
        if f.suffix.lower() == ".doc" and f.with_suffix(".docx").exists():
            continue
        try:
            loaded = load_document(f)
        except Exception as e:
            log.error("skipping %s: %s", f.name, e)
            print(f"  ! skipped {f.name}: {e}")
            continue
        for w in loaded.warnings:
            print(f"  ! {f.name}: {w}")
        meta = extract_meta(loaded.filename, loaded.pages)
        meta.pages_estimated = loaded.pages_estimated
        metas[loaded.filename] = meta
        pages[loaded.filename] = loaded.pages

    link_documents(metas, {k: "\n".join(v) for k, v in pages.items()})
    if overrides_path and overrides_path.exists():
        apply_overrides(metas, yaml.safe_load(overrides_path.read_text()) or {})

    chunks = []
    for doc_id, pg in pages.items():
        chunks.extend(chunk_pages(doc_id, pg))
    idx = BM25Index(chunks, metas, pages)
    idx.save(index_dir)
    return idx


def describe(idx: BM25Index) -> str:
    lines = [f"{len(idx.docs)} documents, {sum(m.pages for m in idx.docs.values())} pages, "
             f"{len(idx.chunks)} chunks", ""]
    for m in sorted(idx.docs.values(), key=lambda m: (m.date or "", m.doc_id)):
        rel = []
        if m.supersedes:
            rel.append("supersedes " + ", ".join(m.supersedes))
        if m.amends:
            rel.append("amends " + ", ".join(m.amends))
        lines.append(f"- {m.doc_id}  [{m.label()}]  status={m.status}"
                     + (f"  ({'; '.join(rel)})" if rel else "")
                     + (f"\n    {m.title[:110]}" if m.title else ""))
    return "\n".join(lines)
