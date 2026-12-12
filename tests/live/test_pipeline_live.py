import json

import pytest

from agents.critique_pure import decide_pass, hard_gates, is_vague, weighted_score
from agents.verification_pure import independence_groups
from config import get_settings
from schemas.report_schema import Report
from tests.live.conftest import db
from tools.citation_checker import check_citations, numbers

pytestmark = pytest.mark.live
OWNED = {"retrieval": {"sub_queries", "chunks", "warnings"}, "verification": {"claims", "warnings"},
         "synthesis": {"drafts", "iteration", "warnings"}, "critique": {"critiques", "warnings"}}


def chunks_of(state):
    return {c["chunk_ref"]: c for c in state["chunks"]}


# ---------------- retrieval ----------------
def test_retrieval_found_real_sources_with_sane_chunks(chain):
    st = chain["state"]
    assert 1 <= len(st["sub_queries"]) <= get_settings().max_subqueries and len(st["chunks"]) >= 8
    assert len({c["domain"] for c in st["chunks"]}) >= 3
    for c in st["chunks"]:
        assert c["chunk_ref"].startswith(c["source_ref"] + "-C") and c["text"].strip() and c["origin"] == "web"
        assert c["url"].startswith("http") and 0 <= c["reliability"] <= 1


# ---------------- verification ----------------
def test_every_claim_has_evidence_and_a_status_the_rules_allow(chain):
    st = chain["state"]
    ck = chunks_of(st)
    lookup = {}
    for c in ck.values():
        e = lookup.setdefault(c["source_ref"], {"publisher_group": c["publisher_group"], "duplicate_of": None})
        e["duplicate_of"] = e["duplicate_of"] or c.get("duplicate_of")
    min_ind = 2
    for c in st["claims"]:
        sup = [e["chunk_ref"] for e in c["evidence"] if e["stance"] == "supports"]
        assert c["evidence"] and 0 <= c["confidence"] <= 1
        assert c["independent_source_count"] == len(independence_groups([ck[r]["source_ref"] for r in sup], lookup))
        if not sup:
            assert c["status"] == "unsupported" and c["confidence"] == 0 and not c["allowed_citations"]
        elif c["status"] == "verified":
            assert c["independent_source_count"] >= min_ind
        elif c["status"] == "low_confidence":
            assert c["independent_source_count"] < min_ind
        else:
            assert c["status"] == "conflicting" and c["confidence"] <= 0.4
        assert bool(c["conflict_group_id"]) == (c["status"] == "conflicting")
        assert set(sup) <= set(c["allowed_citations"]) <= set(ck)


def test_supporting_passages_contain_the_claims_numbers(chain):
    """A support link whose passage lacks the claim's numbers is a judge mistake; a few are tolerated, a pattern is not."""
    st = chain["state"]
    ck = chunks_of(st)
    links = bad = 0
    for c in st["claims"]:
        key = [n for n in numbers(c["text"]) if len(n.replace(".", "")) >= 2 and not 1900 <= float(n) <= 2100]
        for e in c["evidence"]:
            if e["stance"] == "supports" and key:
                links += 1
                have = numbers(ck[e["chunk_ref"]]["text"])
                bad += any(n not in have for n in key)
    assert links < 10 or bad / links <= 0.15, f"{bad} of {links} support links lack the claim's numbers"  # tiny samples say nothing


def test_at_least_one_claim_is_verified_or_the_run_says_why(chain):
    st = chain["state"]
    assert any(c["status"] == "verified" for c in st["claims"]) or st["critiques"][-1]["feedback"]


# ---------------- synthesis ----------------
def test_report_is_valid_and_every_statement_obeys_the_citation_rules(chain):
    st = chain["state"]
    ck, by_ref = chunks_of(st), {c["claim_ref"]: c for c in st["claims"]}
    rep = Report.model_validate(st["drafts"][-1]["report"])
    rank = {"conflicting": 0, "low_confidence": 1, "verified": 2}
    stmts = [s for sec in [rep.executive_summary, *rep.sections] for s in sec.statements]
    stmts += [p for n in rep.confidence_notes.conflicts for p in n.positions] + rep.confidence_notes.low_confidence
    assert stmts
    for s in stmts:
        assert set(s.citations) <= set(ck) and set(s.claim_refs) <= set(by_ref)
        assert all(by_ref[r]["status"] != "unsupported" for r in s.claim_refs)
        assert set(s.citations) <= {c for r in s.claim_refs for c in by_ref[r]["allowed_citations"]}
        assert s.confidence_label == min((by_ref[r]["status"] for r in s.claim_refs), key=rank.get)
    assert len(" ".join(s.text for s in rep.executive_summary.statements).split()) <= 150
    shown = {r for n in rep.confidence_notes.conflicts for p in n.positions for r in p.claim_refs}
    assert {c["claim_ref"] for c in st["claims"] if c["status"] == "conflicting"} <= shown  # no hidden conflict
    assert {s.source_ref for s in rep.sources} >= {c.split("-")[0] for s in stmts for c in s.citations}


def test_the_report_cites_only_what_the_run_retrieved_and_report_type_sections_match(chain):
    st = chain["state"]
    rep = st["drafts"][-1]["report"]
    keys = {s["key"] for s in rep["sections"]}
    allowed = {"competitor_brief": ("findings:", "pricing_comparison", "market_notes"),
               "regulatory_summary": ("applicable_regulations", "obligations", "effective_dates", "open_questions")}[chain["report_type"]]
    assert keys and all(k.startswith(allowed) for k in keys)
    assert rep["report_type"] == chain["report_type"] and st["iteration"] == 1


# ---------------- critique ----------------
def test_critique_is_consistent_with_an_independent_recomputation(chain):
    st = chain["state"]
    c = st["critiques"][-1]
    rep = Report.model_validate(st["drafts"][-1]["report"])
    ck = {r: v["text"] for r, v in chunks_of(st).items()}
    from services.embed_service import get_embedder

    again = check_citations(rep, ck, st["claims"], get_embedder())
    assert c["hard_gate_failures"] == hard_gates(rep, again, st["claims"])  # the gates are deterministic
    assert c["overall_score"] == weighted_score(c["scores"]) and all(0 <= v <= 1 for v in c["scores"].values())
    assert c["scores"]["completeness"] <= c["citation_check"]["coverage"] + 1e-9
    assert c["passed"] == decide_pass(c["overall_score"], c["hard_gate_failures"], c["pass_threshold"])
    assert all(not is_vague(f["instruction"]) for f in c["feedback"]) and c["rationale"]
    if c["hard_gate_failures"]:
        assert not c["passed"] and any(f["severity"] == "critical" for f in c["feedback"])


# ---------------- persistence and traces ----------------
def test_database_round_trip_traces_events_and_ledger(chain):
    st, rid, llm = chain["state"], str(chain["rid"]), chain["llm"]
    claims = {r["claim_ref"]: r for r in db("SELECT * FROM claims WHERE run_id=:r", r=rid)}
    assert set(claims) == {c["claim_ref"] for c in st["claims"]}
    assert all(claims[c["claim_ref"]]["status"] == c["status"] for c in st["claims"])
    (rev,) = db("SELECT * FROM report_revisions WHERE run_id=:r", r=rid)
    assert rev["content"] == json.loads(json.dumps(st["drafts"][-1]["report"])) and rev["markdown"].startswith("# ")
    (crit,) = db("SELECT * FROM critiques WHERE run_id=:r", r=rid)
    assert crit["passed"] == st["critiques"][-1]["passed"] and str(crit["revision_id"]) == str(rev["id"])
    in_run = {str(r["id"]) for r in db("SELECT id FROM source_chunks WHERE run_id=:r", r=rid)}
    cites = db("SELECT chunk_id FROM report_citations WHERE revision_id=:v", v=rev["id"])
    assert cites and {str(r["chunk_id"]) for r in cites} <= in_run
    tr = db("SELECT agent::text a, status::text s FROM agent_traces WHERE run_id=:r ORDER BY step_index", r=rid)
    assert [(t["a"], t["s"]) for t in tr] == [(a, "succeeded") for a in ("retrieval", "verification", "synthesis", "critique")]
    ev = [e["event"] for e in db("SELECT event FROM run_events WHERE run_id=:r ORDER BY seq", r=rid)]
    assert ev.count("agent_started") == ev.count("agent_completed") == 4
    ledger = db("SELECT count(*) n, bool_and(success) ok, sum(prompt_tokens) tin FROM llm_calls WHERE run_id=:r", r=rid)[0]
    assert ledger["n"] == llm.calls and ledger["ok"] and ledger["tin"] == llm.tokens_in > 0
    assert 6 <= llm.calls <= 35  # the documented call budget (AGENTS.md)
