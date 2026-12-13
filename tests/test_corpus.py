from planner.config import RetrievalConfig
from planner.corpus.metadata import parse_date
from planner.pipeline.retrieve import retrieve
from planner.pipeline.verify import check_citations, find_quote


def test_metadata_extracted(corpus):
    docs = corpus["index"].docs
    main = docs["01_sebi_retail_algo.pdf"]
    assert main.issuer == "SEBI"
    assert main.date == "2025-02-04"
    assert main.ref == "SEBI/HO/TEST/CIR/2025/0001"
    assert "retail investors" in main.title
    assert main.pages == 2
    assert docs["00_sebi_algo_2012.pdf"].issuer == "SEBI"  # upper-case letterhead, no "SEBI/" ref
    nse = docs["02_nse_timeline.docx"]
    assert nse.issuer == "NSE" and nse.date == "2025-09-30"


def test_docx_page_breaks_give_real_pages(corpus):
    pages = corpus["index"].pages["02_nse_timeline.docx"]
    assert len(pages) == 2
    assert "orders per second" in pages[1]
    assert not corpus["index"].docs["02_nse_timeline.docx"].pages_estimated


def test_amendment_graph(corpus):
    docs = corpus["index"].docs
    assert "01_sebi_retail_algo.pdf" in docs["02_nse_timeline.docx"].amends
    assert docs["01_sebi_retail_algo.pdf"].status == "amended"
    assert docs["01_sebi_retail_algo.pdf"].amended_by == ["02_nse_timeline.docx"]
    assert docs["02_nse_timeline.docx"].status == "in_force"


def test_chunks_keep_pages(corpus):
    idx = corpus["index"]
    for c in idx.chunks:
        assert c.text.split()[0] in idx.pages[c.doc_id][c.page - 1]


def test_retrieval_finds_relevant_and_newer(corpus):
    ev = retrieve(corpus["index"], "Can a fintech share one API key for all its users?",
                  ["shared API key static IP"], RetrievalConfig(top_k=4))
    docs = [e.chunk.doc_id for e in ev]
    assert "01_sebi_retail_algo.pdf" in docs
    assert "02_nse_timeline.docx" in docs  # pulled in because it amends 01


def test_parse_date_formats():
    assert str(parse_date("dated 4th May, 2025")) == "2025-05-04"
    assert str(parse_date("on 05-Sep-2025")) == "2025-09-05"


def test_find_quote():
    src = "API access shall be allowed only through a unique vendor client specific API key and static IP."
    assert find_quote("unique vendor client specific API key", src)
    assert find_quote("API access shall be allowed only thru a unique vendor client specific API key", src)
    assert find_quote("brokers may share API keys freely", src) is None


def test_check_citations_drops_invented(corpus):
    idx = corpus["index"]
    ev = retrieve(idx, "API key static IP", [], RetrievalConfig(top_k=3))
    label = next(e.label for e in ev if "static IP" in e.chunk.text)
    draft = {"plan": [
        {"step": "Use unique API keys", "why": "x",
         "citations": [{"evidence": label, "quote": "unique vendor client specific API key and static IP"}]},
        {"step": "Invented", "why": "x",
         "citations": [{"evidence": label, "quote": "the regulator allows anything"},
                       {"evidence": "E99", "quote": "unique vendor client specific API key"}]},
    ]}
    claims, warnings = check_citations(draft, ev, idx)
    assert len(claims[0].citations) == 1 and claims[0].citations[0].page == 2
    assert claims[1].citations == [] and claims[1].dropped_citations == 2
    assert warnings
