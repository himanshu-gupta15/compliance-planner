"""Download the stand-in corpus: 16 official SEBI/NSE documents from the regulators' sites.

Used for development because the assignment's own zip was not available. With that zip,
skip this script and put the zip in data/raw instead.

    python scripts/fetch_public_corpus.py        # then: planner ingest
"""
import io
import sys
import zipfile
from pathlib import Path

import httpx

RAW = Path(__file__).resolve().parent.parent / "data" / "raw"
SEBI = "https://www.sebi.gov.in/sebi_data/"
NSE = "https://nsearchives.nseindia.com/"
CIRC = NSE + "content/circulars/"
MODALITIES = CIRC + "INVG69255.zip"
# file name in data/raw -> (url, member of the zip if the url is a zip)
FILES = {
    "01_SEBI_2012-03-30_algo_guidelines.pdf": (SEBI + "attachdocs/1333109064175.pdf", None),
    "02_NSE_CMTR20662_2012-04-30_algo_guidelines.pdf": (CIRC + "CMTR20662.pdf", None),
    "03_SEBI_master_circular_ch2_trading_software_2023.pdf":
        (SEBI + "commondocs/oct-2023/Chapter-2-Trading_Software_and_Technology_p.pdf", None),
    "04_SEBI_2025-02-04_retail_algo.pdf": (SEBI + "attachdocs/feb-2025/1738665456458.pdf", None),
    "05_NSE_INVG67858_implementation_standards.pdf": (CIRC + "INVG67858.pdf", None),
    "06_NSE_INVG69255_operational_modalities_cover.pdf": (MODALITIES, "INVG69255.pdf"),
    "07_NSE_INVG69255_detailed_operational_modalities.pdf":
        (MODALITIES, "Detailed Operational Modalities_Retail Algo.pdf"),
    "08_NSE_INVG69255_annex2_empanelment_criteria.docx":
        (MODALITIES, "Annexure 2 - Criteria for Empanelment of Algo Provider.docx"),
    "09_NSE_INVG69255_annex1_algo_provider_undertaking.docx":
        (MODALITIES, "Annexure 1 - Algo Provider Undertaking.docx"),
    "10_NSE_INVG69289_corrigendum.pdf": (CIRC + "INVG69289.pdf", None),
    "11_SEBI_2025-09-30_timeline_extension.pdf": (SEBI + "attachdocs/sep-2025/1759232056254.pdf", None),
    "12_NSE_FAQ_retail_algo_2025-11-03.pdf":
        (NSE + "web/sites/default/files/inline-files/FAQ_Retail_Algo_03112025_NSE.pdf", None),
    "13_SEBI_2026-02-06_master_circular_research_analysts.pdf":
        (SEBI + "attachdocs/feb-2026/1770375507051.pdf", None),
    "14_NSE_INVG73992_2026-04-30.pdf":
        (NSE + "web/mediaattachment/2026-05/INVG73992_20260526172546.zip", "INVG73992.pdf"),
    "15_SEBI_2026-08-03_PaRRVA_extension.pdf": (SEBI + "attachdocs/aug-2026/1785760104221.pdf", None),
    "16_SEBI_2026-10-23_RA_call_records.pdf": (SEBI + "attachdocs/oct-2026/1792753022042.pdf", None),
}


def download(http: httpx.Client, url: str, attempts: int = 4) -> bytes:
    for i in range(attempts):  # sebi.gov.in often drops the connection half-way
        try:
            return http.get(url).raise_for_status().content
        except httpx.TransportError:
            if i == attempts - 1:
                raise
    raise AssertionError("unreachable")


def main() -> int:
    RAW.mkdir(parents=True, exist_ok=True)
    cache: dict[str, bytes] = {}
    failed = 0
    transport = httpx.HTTPTransport(retries=3)
    with httpx.Client(timeout=300, follow_redirects=True, headers={"user-agent": "Mozilla/5.0"},
                      transport=transport) as http:
        for name, (url, member) in FILES.items():
            if (RAW / name).exists():
                continue
            try:
                if url not in cache:
                    cache[url] = download(http, url)
                data = cache[url]
                if member:
                    with zipfile.ZipFile(io.BytesIO(data)) as z:
                        data = z.read(next(n for n in z.namelist() if n.endswith("/" + member) or n == member))
                if not data.startswith((b"%PDF", b"PK")):
                    raise ValueError("not a PDF/Word file (the site may be refusing the request)")
                (RAW / name).write_bytes(data)
                print(f"ok      {name}")
            except (httpx.HTTPError, StopIteration, ValueError, zipfile.BadZipFile) as e:
                failed += 1
                print(f"FAILED  {name}: {e!r}\n        {url}")
    print(f"{len(FILES) - failed}/{len(FILES)} documents in {RAW}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
