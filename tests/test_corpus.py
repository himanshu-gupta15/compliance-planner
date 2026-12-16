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


def test_find_quote_is_fast_on_a_miss_and_tolerates_pdf_spacing():
    import time

    page = " ".join(f"word{i % 97} clause{i % 31}" for i in range(1500))
    t0 = time.perf_counter()
    assert find_quote("the regulator permits all such arrangements without any conditions at all", page) is None
    assert time.perf_counter() - t0 < 0.1
    assert find_quote("Non-NEAT Frontend facility", "referred to as 'Non -NEAT Fronte nd' facility is")


def test_real_world_letterheads():
    """Formats taken from real SEBI/NSE circulars."""
    from planner.corpus.metadata import extract_meta, link_documents

    feb = "CIRCULAR\nSEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013 February 4, 2025\nSubject: Safer participation\n\n1. x"
    ext = ("CIRCULAR\nSEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/132 September 30, 2025\nSub: Extension of timeline for "
           "implementation of SEBI Circular dated\nFebruary 04, 2025 on algos\n1. text")
    annex = ("Annexure I\nDetailed operational modalities\n1.1. SEBI, vide circular no. "
             "SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013 dated February 4, 2025 issued")
    old = "CIRCULAR\nCIR/MRD/DP/ 09 /2012 March 30, 2012\nSub: Broad Guidelines\n\n1. y"
    texts = {"feb": feb, "ext": ext, "annex": annex, "old": old}
    metas = {k: extract_meta(k, [t]) for k, t in texts.items()}
    assert metas["old"].ref == "CIR/MRD/DP/09/2012"
    assert metas["annex"].ref is None and metas["annex"].date is None  # cited, not its own
    link_documents(metas, texts)
    assert metas["feb"].amended_by == ["ext"]


def test_quote_under_wrong_label_is_repointed(corpus):
    idx = corpus["index"]
    ev = retrieve(idx, "API key static IP kill switch timeline", [], RetrievalConfig(top_k=5))
    right = next(e for e in ev if "static IP" in e.chunk.text)
    wrong = next(e for e in ev if e.chunk.doc_id != right.chunk.doc_id)
    draft = {"plan": [{"step": "Use unique keys", "why": "", "citations": [
        {"evidence": wrong.label, "quote": "unique vendor client specific API key and static IP"}]}]}
    claims, _ = check_citations(draft, ev, idx)
    assert claims[0].citations[0].document == right.chunk.doc_id


def test_newest_evidence_first(corpus):
    ev = retrieve(corpus["index"], "algo orders kill switch API timeline", [], RetrievalConfig(top_k=6))
    dates = [corpus["index"].docs[e.chunk.doc_id].date for e in ev]
    assert dates == sorted(dates, reverse=True)
