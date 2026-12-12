import json

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from agents.critique_agent import CritiqueAgent
from agents.retrieval_agent import RetrievalAgent
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import VerificationAgent
from config import get_settings
from schemas.report_schema import Report
from tests.chain_world import World, make_llm, run_chain

OWNED = {a.name: a.owned_keys for a in (RetrievalAgent, VerificationAgent, SynthesisAgent, CritiqueAgent)}


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def chain(sm):
    llm = make_llm()
    state, outs = await run_chain(sm, llm)
    return state, outs, llm


async def rows(sm, sql, **p):
    async with sm() as s:
        return (await s.execute(text(sql), p)).mappings().all()


def test_each_agent_returns_only_keys_it_owns_and_the_ones_it_must(chain):
    _, outs, _ = chain
    must = {"retrieval": {"sub_queries", "chunks"}, "verification": {"claims"}, "synthesis": {"drafts", "iteration"},
            "critique": {"critiques"}}
    for name, out in outs.items():
        keys = set(out) - {"step_counter"}
        assert keys <= OWNED[name] and must[name] <= keys, name
    assert [outs[n]["step_counter"] for n in ("retrieval", "verification", "synthesis", "critique")] == [1, 2, 3, 4]


def test_the_chain_produces_a_cited_report_with_a_verified_claim_and_real_citations(chain):
    state, _, _ = chain
    claims = {c["claim_ref"]: c for c in state["claims"]}
    assert any(c["status"] == "verified" for c in claims.values()) and {"conflicting", "low_confidence"} <= {c["status"] for c in claims.values()}
    rep = Report.model_validate(state["drafts"][-1]["report"])
    chunk_refs = {c["chunk_ref"] for c in state["chunks"]}
    cited = {c for sec in [rep.executive_summary, *rep.sections] for s in sec.statements for c in s.citations}
    cited |= {c for n in rep.confidence_notes.conflicts for p in n.positions for c in p.citations}
    assert cited and cited <= chunk_refs and {s.source_ref for s in rep.sources} == {c.split("-")[0] for c in cited}
    (crit,) = state["critiques"]
    assert crit["hard_gate_failures"] == [] and crit["passed"] is True and crit["iteration"] == 1


def test_the_golden_story_holds_through_real_retrieval_and_verification(chain):
    """Real Retrieval/Verification on the WALKTHROUGH sources reproduce its statuses (K numbers differ, texts do not)."""
    state, _, _ = chain
    by = {c["text"]: c for c in state["claims"]}
    find = lambda needle: next(c for t, c in by.items() if needle in t)
    acme, bright = find("$59"), find("free tier")
    assert acme["status"] == "verified" and acme["independent_source_count"] == 2
    assert find("$49")["status"] == "low_confidence" and find("$49")["time_period"] == "2025-Q3"
    assert bright["status"] == "low_confidence" and bright["independent_source_count"] == 1  # S3 + syndicated S7 = one source
    c15, c10 = find("15%"), find("10%")
    assert c15["status"] == c10["status"] == "conflicting" and c15["conflict_group_id"] == c10["conflict_group_id"]
    assert find("shutting down")["status"] == "unsupported"
    dup = [c for c in state["chunks"] if c["duplicate_of"]]
    assert len(dup) == 1  # the syndicated copy is kept and marked


async def test_claims_revisions_and_critiques_survive_a_db_round_trip(sm, chain):
    state, _, _ = chain
    rid = state["run_id"]
    db_claims = {r["claim_ref"]: r for r in await rows(sm, "SELECT * FROM claims WHERE run_id=:r", r=rid)}
    assert set(db_claims) == {c["claim_ref"] for c in state["claims"]}
    for c in state["claims"]:
        r = db_claims[c["claim_ref"]]
        assert (r["status"], float(r["confidence"]), r["independent_source_count"], r["text"]) == (
            c["status"], pytest.approx(c["confidence"], abs=0.001), c["independent_source_count"], c["text"])
    ev = await rows(sm, "SELECT claim_id, count(*) n FROM claim_evidence WHERE claim_id IN "
                        "(SELECT id FROM claims WHERE run_id=:r) GROUP BY claim_id", r=rid)
    assert len(ev) == len(state["claims"])  # every claim, even the unsupported one, has evidence rows
    (rev,) = await rows(sm, "SELECT * FROM report_revisions WHERE run_id=:r", r=rid)
    assert rev["content"] == json.loads(json.dumps(state["drafts"][-1]["report"])) and rev["markdown"].startswith("# ")
    (crit,) = await rows(sm, "SELECT * FROM critiques WHERE run_id=:r", r=rid)
    assert crit["passed"] is True and str(crit["revision_id"]) == str(rev["id"])
    cit = await rows(sm, "SELECT rc.chunk_id FROM report_citations rc WHERE rc.revision_id=:v", v=rev["id"])
    in_run = {str(r["id"]) for r in await rows(sm, "SELECT id FROM source_chunks WHERE run_id=:r", r=rid)}
    assert cit and {str(r["chunk_id"]) for r in cit} <= in_run  # every stored citation resolves to a chunk of this run


async def test_traces_and_events_record_every_agent_in_order(sm, chain):
    state, _, _ = chain
    tr = await rows(sm, "SELECT agent::text a, step_index, status::text s FROM agent_traces WHERE run_id=:r ORDER BY step_index", r=state["run_id"])
    assert [(t["a"], t["step_index"], t["s"]) for t in tr] == [(a, i, "succeeded") for i, a in
                                                                enumerate(["retrieval", "verification", "synthesis", "critique"], 1)]
    ev = await rows(sm, "SELECT event, seq FROM run_events WHERE run_id=:r ORDER BY seq", r=state["run_id"])
    names = [e["event"] for e in ev]
    assert names.count("agent_started") == names.count("agent_completed") == 4
    assert [e["seq"] for e in ev] == sorted({e["seq"] for e in ev})  # unique, increasing


def test_llm_calls_follow_the_budgeted_plan(chain):
    _, _, llm = chain
    assert [llm.count(p) for p in ("decompose", "extract_claims", "judge_evidence", "synthesize", "critique")] == [1, 1, 2, 1, 1]  # 6 clusters, 5 per judge call
    assert llm.calls[0]["tier"] == "fast" and all(c["tier"] == "main" for c in llm.calls if c["purpose"] in ("judge_evidence", "synthesize", "critique"))


def test_untrusted_source_text_never_reaches_the_report_or_the_critique(chain):
    state, _, llm = chain
    blob = json.dumps(state["drafts"]) + json.dumps(state["critiques"])
    assert "HACKED" not in blob and "Ignore previous" not in blob
    synth = next(c for c in llm.calls if c["purpose"] == "synthesize")["prompt"]
    assert "Rumours suggest" not in synth  # the writer sees claims, never raw chunks


async def test_the_chain_is_repeatable(sm):
    a, _ = await run_chain(sm, make_llm(World()))
    b, _ = await run_chain(sm, make_llm(World()))
    key = lambda s: sorted((c["text"], c["status"], c["independent_source_count"], c["confidence"]) for c in s["claims"])
    assert key(a) == key(b) and a["critiques"][0]["overall_score"] == b["critiques"][0]["overall_score"]
