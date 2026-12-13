import copy

import pytest

from config import Settings
from schemas.report_schema import Report
from services.embed_service import Embedder
from tools.citation_checker import check_citations, has_fact

CHUNKS = {
    "S1-C1": "Acme Analytics' Pro plan now costs $59 per month, effective March 2026.",
    "S2-C1": "Acme's Pro tier is $708 a year when billed annually (2026 price list).",
    "S3-C1": "Brightlytics launches a free tier for teams of up to 3 users (Feb 2026).",
    "S5-C1": "Chartwell raised list prices by 15% in January 2026.",
    "S6-C1": "Chartwell's 2026 increase was 10% across all plans.",
    "S8-C1": "Rumours suggest Brightlytics is shutting down.",
}
CLAIMS = [
    {"claim_ref": "K1", "status": "verified", "text": "Acme Pro costs $59 per month in 2026",
     "allowed_citations": ["S1-C1", "S2-C1"], "sub_query_index": 0},
    {"claim_ref": "K3", "status": "low_confidence", "text": "Brightlytics free tier for up to 3 users",
     "allowed_citations": ["S3-C1"], "sub_query_index": 1},
    {"claim_ref": "K4", "status": "conflicting", "text": "Chartwell raised prices 15% in 2026",
     "allowed_citations": ["S5-C1"], "sub_query_index": 2},
    {"claim_ref": "K5", "status": "conflicting", "text": "Chartwell raised prices 10% in 2026",
     "allowed_citations": ["S6-C1"], "sub_query_index": 2},
    {"claim_ref": "K6", "status": "unsupported", "text": "Brightlytics is shutting down",
     "allowed_citations": [], "sub_query_index": 1},
]


def st(text, cites, refs, label):
    return {"text": text, "citations": cites, "claim_refs": refs, "confidence_label": label}


def base_report():
    acme = st("Acme Analytics' Pro plan costs $59 per month in 2026.", ["S1-C1", "S2-C1"], ["K1"], "verified")
    bright = st("One source reports Brightlytics added a free tier for up to 3 users.", ["S3-C1"], ["K3"], "low_confidence")
    c15 = st("Biz Journal reports a 15% increase in 2026.", ["S5-C1"], ["K4"], "conflicting")
    c10 = st("Analytics Review reports a 10% increase in 2026.", ["S6-C1"], ["K5"], "conflicting")
    sec = lambda key, title, stmts: {"key": key, "title": title, "statements": stmts}
    return {
        "title": "SaaS analytics pricing", "query": "q query", "report_type": "competitor_brief",
        "executive_summary": sec("executive_summary", "Executive summary", [acme]),
        "sections": [sec("findings:Acme Analytics", "Acme Analytics", [acme]),
                     sec("findings:Brightlytics", "Brightlytics", [bright]),
                     sec("findings:Chartwell", "Chartwell", [c15, c10])],
        "confidence_notes": {"conflicts": [{"topic": "Chartwell 2026 price increase", "positions": [c15, c10],
                                            "note": "The sources disagree."}],
                             "low_confidence": [bright], "limitations": []},
        "sources": [{"source_ref": "S1", "title": "T", "url": "https://t.example/a", "domain": "t.example",
                     "origin": "web", "retrieved_at": "2026-12-12T00:00:00Z"}],
        "generated_at": "2026-12-12T00:00:00Z",
    }


def run(mutate=None, embedder=None, **kw):
    d = base_report()
    if mutate:
        mutate(d)
    return check_citations(Report.model_validate(d), CHUNKS, copy.deepcopy(CLAIMS), embedder, **kw)


@pytest.fixture
def emb():
    return Embedder(Settings(_env_file=None, gemini_api_key="x", tavily_api_key="x", postgres_password="x",
                             api_key="x", embedding_backend="hash"))


def test_valid_report_passes_clean(emb):
    r = run(embedder=emb)
    assert r.ok and not r.missing_ids and not r.uncited and not r.foreign_citations
    assert not r.label_mismatches and not r.unsupported_leaks and not r.numeric_mismatch and not r.weak_support


def test_unknown_citation_id_flagged_hg2():
    def m(d):
        d["sections"][0]["statements"][0]["citations"] = ["S99-C1"]

    r = run(m)
    assert r.missing_ids == ["S99-C1"] and not r.ok


def test_uncited_estimate_in_conflict_note_flagged_hg1():
    r = run(lambda d: d["confidence_notes"]["conflicts"][0].update(note="The real figure is probably about 12%."))
    assert r.uncited and r.uncited[0]["where"] == "conflict:0:note" and not r.ok


def test_uncited_table_cell_and_limitation_facts_flagged():
    def m(d):
        d["sections"][0]["table"] = [{"c": {"value": "Acme", "citations": []}, "p": {"value": "$59", "citations": []}}]
        d["confidence_notes"]["limitations"] = ["Revenue was $5M", "No verified information found on Zeta (retrieved 2026-12-12)."]

    wheres = [u["where"] for u in run(m).uncited]
    assert "findings:Acme Analytics:table[0].p" in wheres and "limitations[0]" in wheres
    assert not any("table[0].c" in w or "limitations[1]" in w for w in wheres)


def test_cited_table_cell_ok():
    def m(d):
        d["sections"][0]["table"] = [{"p": {"value": "$59", "citations": ["S1-C1"]}}]

    assert not run(m).uncited


def test_foreign_citation_hg6():
    def m(d):
        d["sections"][1]["statements"][0]["citations"] = ["S3-C1", "S8-C1"]

    r = run(m)
    assert r.foreign_citations and r.foreign_citations[0]["citations"] == ["S8-C1"] and not r.ok


def test_label_mismatch_hg7():
    def m(d):
        d["sections"][2]["statements"][0]["confidence_label"] = "verified"

    r = run(m)
    assert r.label_mismatches and r.label_mismatches[0]["expected"] == "conflicting"


def test_unsupported_claim_leak_by_reference_hg5():
    def m(d):
        d["sections"][1]["statements"][0].update(claim_refs=["K3", "K6"])

    assert run(m).unsupported_leaks[0]["claims"] == ["K6"]


def test_unsupported_claim_leak_by_paraphrase_hg5(emb):
    def m(d):
        d["sections"][1]["statements"].append(st("Brightlytics is shutting down.", ["S3-C1"], ["K3"], "low_confidence"))

    assert run(m, embedder=emb).unsupported_leaks
    assert not run(m, embedder=None).unsupported_leaks  # paraphrase detection needs embeddings


def test_numeric_mismatch_flagged_but_not_a_gate():
    def m(d):
        d["sections"][0]["statements"][0]["text"] = "Acme Analytics' Pro plan costs $79 per month in 2026."

    r = run(m)
    assert r.numeric_mismatch and r.numeric_mismatch[0]["numbers_missing"] == ["79"] and r.ok


def test_weak_support_when_text_unrelated(emb):
    def m(d):
        d["sections"][1]["statements"][0]["text"] = "Zebras migrate across the plains every spring season."

    assert run(m, embedder=emb).weak_support


def test_coverage_ratio():
    req = [("findings:Acme Analytics", "Acme Analytics"), ("findings:Zeta", "Zeta"), ("findings:Chartwell", "Chartwell")]
    assert run(required_sections=req, sub_queries=["a", "b", "c"]).coverage == pytest.approx(5 / 6)
    r = run(lambda d: d["confidence_notes"].update(limitations=["No verified information found on Zeta (retrieved 2026-12-12)."]),
            required_sections=req, sub_queries=["a", "b", "c"])
    assert r.coverage == 1.0


@pytest.mark.parametrize("text,expected", [
    ("about 12%", True), ("raised to $59", True), ("3 users", True), ("in 2026", False),
    ("The sources disagree.", False), ("EUR 5", True),
])
def test_has_fact(text, expected):
    assert has_fact(text) is expected


def test_a_statement_built_from_its_own_claim_is_not_a_leak_of_a_near_identical_unsupported_claim(emb):
    """Regression from a real run: an unsupported 'costs $20 yearly' claim is worded almost like the true
    'costs $20 per month, billed yearly' claim, so every correct statement about the true one was flagged HG5."""
    claims = copy.deepcopy(CLAIMS) + [{"claim_ref": "K7", "status": "unsupported", "allowed_citations": [],
                                       "text": "Acme Pro costs $59 per month in 2026 yearly", "sub_query_index": 0}]

    def check(text):
        d = base_report()
        d["executive_summary"]["statements"] = [st(text, ["S1-C1", "S2-C1"], ["K1"], "verified")]
        return check_citations(Report.model_validate(d), CHUNKS, copy.deepcopy(claims), emb)

    assert not check("Acme Pro costs $59 per month in 2026.").unsupported_leaks  # closest to its own claim K1
    assert check("Acme Pro costs $59 per month in 2026 yearly.").unsupported_leaks  # closest to the unsupported K7
