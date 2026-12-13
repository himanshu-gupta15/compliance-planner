"""Shared fixtures: a tiny synthetic corpus (test fixtures, not real circulars)
and components wired to the in-process fake provider."""
from __future__ import annotations

import os
import zlib
from pathlib import Path

import httpx
import pytest

from planner.config import Settings
from planner.corpus.ingest import build_index
from planner.devtools.fake_llm import app as fake_app
from planner.llm.budget import BudgetLedger
from planner.service import build_components

ROOT = Path(__file__).resolve().parent.parent


def make_pdf(path: Path, pages: list[list[str]]) -> None:
    """Write a minimal, valid PDF with one text line per entry."""
    objs: list[bytes] = []
    n_pages = len(pages)
    font_id = 3 + 2 * n_pages
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n_pages))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    for i, lines in enumerate(pages):
        content = "BT /F1 10 Tf 40 800 Td 12 TL\n"
        for ln in lines:
            esc = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            content += f"({esc}) Tj T*\n"
        content += "ET"
        data = zlib.compress(content.encode("latin-1"))
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {4 + 2 * i} 0 R "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode())
        objs.append(f"<< /Length {len(data)} /Filter /FlateDecode >>\nstream\n".encode() + data + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    path.write_bytes(bytes(out))


def make_docx(path: Path, pages: list[list[str]]) -> None:
    import docx
    from docx.enum.text import WD_BREAK

    d = docx.Document()
    for i, lines in enumerate(pages):
        for ln in lines:
            d.add_paragraph(ln)
        if i < len(pages) - 1:
            d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    d.save(str(path))


SEBI_MAIN = [
    ["SECURITIES AND EXCHANGE BOARD OF INDIA",
     "CIRCULAR SEBI/HO/TEST/CIR/2025/0001",
     "February 04, 2025",
     "Sub: Safer participation of retail investors in algorithmic trading",
     "1. Algo providers shall be empanelled with the stock exchange as agents of the stock broker.",
     "2. The stock broker shall obtain approval of the exchange for every algo offered to clients.",
     "3. Every algo order shall be tagged with a unique identifier provided by the exchange."],
    ["4. API access shall be allowed only through a unique vendor client specific API key and static IP.",
     "5. Open APIs shall not be permitted and the broker shall not allow shared API keys.",
     "6. Black box algo providers shall register as Research Analyst and maintain a research report.",
     "7. Retail clients may use self developed algos below the orders per second threshold."],
]
SEBI_OLD = [
    ["SECURITIES AND EXCHANGE BOARD OF INDIA",
     "CIRCULAR CIR/TEST/DP/09/2012",
     "March 30, 2012",
     "Sub: Broad guidelines on algorithmic trading",
     "Stock exchanges shall ensure that all algorithmic orders are routed through broker servers.",
     "The stock broker shall have a kill switch to disable algorithmic trading in case of malfunction."],
]
NSE_TIMELINE = [
    ["NATIONAL STOCK EXCHANGE OF INDIA LIMITED",
     "Circular Ref. No: NSE/TEST/12345",
     "September 30, 2025",
     "Sub: Extension of timeline for retail algo framework",
     "In partial modification of SEBI circular SEBI/HO/TEST/CIR/2025/0001 the implementation is extended.",
     "Members shall complete registration of algo products by October 31, 2025."],
    ["The threshold of orders per second is 10 orders per second per exchange per segment.",
     "Members shall implement a kill switch available to clients and exchange."],
]


@pytest.fixture(scope="session")
def corpus(tmp_path_factory) -> dict:
    root = tmp_path_factory.mktemp("corpus")
    docs = root / "raw"
    docs.mkdir()
    make_pdf(docs / "01_sebi_retail_algo.pdf", SEBI_MAIN)
    make_pdf(docs / "00_sebi_algo_2012.pdf", SEBI_OLD)
    make_docx(docs / "02_nse_timeline.docx", NSE_TIMELINE)
    idx_dir = root / "index"
    idx = build_index(docs, idx_dir, None)
    return {"root": root, "docs": docs, "index_dir": idx_dir, "index": idx}


def settings_for(corpus: dict, tmp_path: Path, models_cfg: str = "config/models.fake.yaml", **kw) -> Settings:
    base = dict(models_path=ROOT / models_cfg, pipeline_path=ROOT / "config/pipeline.yaml",
                selected_path=tmp_path / "selected.yaml", docs_dir=corpus["docs"], index_dir=corpus["index_dir"],
                cache_dir=tmp_path / "cache", ledger_path=None, max_cost_per_request_usd=1.0,
                total_budget_usd=100.0, max_inflight=64, response_cache_size=0)
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def fake_transport():
    return httpx.ASGITransport(app=fake_app)


@pytest.fixture
def components(corpus, tmp_path, fake_transport):
    os.environ.setdefault("FAKE_LATENCY_MS", "5")
    s = settings_for(corpus, tmp_path)
    return build_components(s, ledger=BudgetLedger(s.total_budget_usd), transport=fake_transport,
                            response_cache=False)
