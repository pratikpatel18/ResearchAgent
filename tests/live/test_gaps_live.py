"""Real-run checks for paths earlier live tests never reached (they were skipped for API quota reasons). No fakes:
every draft below was written by the real model; some are then corrupted on purpose to see the Critique gates fire."""
import asyncio
import copy

import pytest

from agents.base import Deps
from agents.critique_agent import CritiqueAgent
from agents.finalize_agent import FinalizeAgent
from agents.retrieval_agent import RetrievalAgent
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import VerificationAgent
from config import get_settings
from db.session import make_engine, make_sessionmaker
from graph.workflow import initial_state, make_node
from scripts.chain_agents import merge
from scripts.run_graph import run_graph
from services import trace_service as ts
from services.embed_service import get_embedder
from services.llm_client import LLMClient, make_db_recorder
from services.run_service import RunService
from tests.live.conftest import db, have_keys
from tools.web_search import WebSearcher

pytestmark = pytest.mark.live
Q = "Compare 2026 pricing of Notion, Coda and Airtable"


def settings():
    s = get_settings()
    if not have_keys(s):
        pytest.skip("live tests need the LLM provider key and TAVILY_API_KEY in .env")
    return s


async def real_state(s, agents, rtype="competitor_brief"):
    """Run the first agents for real; return (state, deps, run_id, engine). The caller disposes the engine."""
    engine = make_engine()
    sm = make_sessionmaker(engine)
    async with sm() as ses:
        rid = await ts.create_run(ses, Q, rtype)
    searcher = WebSearcher(s.tavily_api_key.get_secret_value(), s.serpapi_api_key.get_secret_value() if s.serpapi_api_key else None)
    deps = Deps(sm, LLMClient(s, recorder=make_db_recorder(sm, rid)), get_embedder(), s, searcher)
    state: dict = dict(initial_state(deps, rid, Q, rtype, s.max_revisions))
    for cls in agents:
        state = merge(state, await cls(deps).run(state))
    return state, deps, rid, engine


# ---------------------------------------------------------------- Phase 6: Critique on corrupted real drafts
def test_critique_gates_fire_on_real_drafts_corrupted_on_purpose():
    s = settings()

    async def go():
        state, deps, rid, engine = await real_state(s, (RetrievalAgent, VerificationAgent, SynthesisAgent))
        try:
            clean = state["drafts"][-1]
            base = clean["report"]
            cases = {}
            unknown = copy.deepcopy(base)  # a citation id nobody retrieved
            unknown["sections"][0]["statements"][0]["citations"].append("S99-C1")
            cases["HG2"] = unknown
            if any(c["status"] == "conflicting" for c in state["claims"]):
                hidden = copy.deepcopy(base)  # the conflict notes are removed
                hidden["confidence_notes"]["conflicts"] = []
                cases["HG3"] = hidden
            weak = [(i, j) for i, sec in enumerate(base["sections"]) for j, st in enumerate(sec["statements"])
                    if st["confidence_label"] != "verified" and st["claim_refs"]]
            if weak:
                lab = copy.deepcopy(base)  # a low-confidence statement relabelled as verified
                i, j = weak[0]
                lab["sections"][i]["statements"][j]["confidence_label"] = "verified"
                cases["HG7"] = lab
            out = {}
            async with deps.sessionmaker() as ses:
                rev = 1
                for gate, report in cases.items():
                    rev += 1
                    report["revision"] = rev
                    rid_rev = await ts.insert_revision(ses, rid, rev, report, "x", [])
                    await ses.commit()
                    mut = {"revision": rev, "revision_id": str(rid_rev), "report": report,
                           "markdown": "x", "changes_made": []}
                    st2 = {**state, "drafts": [mut], "critiques": [], "iteration": rev,
                           "step_counter": state.get("step_counter", 0) + rev * 10}  # own trace step per case
                    res = await CritiqueAgent(deps).run(st2)
                    out[gate] = res["critiques"][-1]
            return out
        finally:
            await engine.dispose()

    out = asyncio.run(go())
    assert out, "no corruption could be applied to this run"
    for gate, c in out.items():
        assert gate in c["hard_gate_failures"], f"{gate} not raised: {c['hard_gate_failures']}"
        assert c["passed"] is False
        crit = [f for f in c["feedback"] if f["severity"] == "critical"]
        assert crit and all(len(f["instruction"]) > 30 for f in crit)  # concrete, not vague


# ---------------------------------------------------------------- Phase 8: stops after a draft exists
def test_budget_and_timeout_after_a_real_draft_finish_best_effort_with_a_warning():
    s = settings()

    async def go():
        state, deps, rid, engine = await real_state(s, (RetrievalAgent, VerificationAgent, SynthesisAgent))
        try:
            deps.llm.spent_usd = deps.llm.budget_usd + 1  # the cost cap is now reached: Critique's first call must refuse
            upd = await make_node(CritiqueAgent(deps))(state)
            assert upd.get("budget_exceeded") and not upd.get("critiques")
            state = {**state, **{k: v for k, v in upd.items() if k != "warnings"}, "warnings": upd["warnings"]}
            fin = await FinalizeAgent(deps).run(state)
            return fin, str(rid)
        finally:
            await engine.dispose()

    fin, rid = asyncio.run(go())
    assert fin["outcome"] == "best_effort" and fin["final_report"] and fin["passed"] is False
    assert any(w["code"] == "unreviewed_draft" for w in fin["warnings"])
    run = db("SELECT status::text s, outcome::text o, error_code, final_score FROM research_runs WHERE id=:r", r=rid)[0]
    assert (run["s"], run["o"], run["error_code"], run["final_score"]) == ("completed", "best_effort", None, None)
    assert db("SELECT 1 FROM reports WHERE run_id=:r", r=rid)

    async def timeout_case():
        state, deps, rid2, engine = await real_state(s, (RetrievalAgent, VerificationAgent, SynthesisAgent))
        try:
            state = {**state, "error": {"code": "TIMEOUT", "message": "run exceeded its time limit"}}
            return await FinalizeAgent(deps).run(state), str(rid2)
        finally:
            await engine.dispose()

    fin2, rid2 = asyncio.run(timeout_case())
    assert fin2["outcome"] == "best_effort" and any(w["code"] == "TIMEOUT" for w in fin2["warnings"])
    assert db("SELECT status::text s FROM research_runs WHERE id=:r", r=rid2)[0]["s"] == "completed"


def test_no_progress_guard_stops_a_real_loop_after_two_revisions():
    s = settings().model_copy(update={"critique_pass_threshold": 1.01, "max_revisions": 5, "min_score_gain": 0.9})
    state, _, _ = asyncio.run(run_graph(Q, "competitor_brief", s))
    assert len(state["drafts"]) == 2 and state["outcome"] == "best_effort", [c["overall_score"] for c in state["critiques"]]
    assert state["critiques"][1]["overall_score"] < state["critiques"][0]["overall_score"] + 0.9


def test_a_real_loop_that_fails_first_and_passes_later_ends_passed_with_the_passing_revision():
    s = settings().model_copy(update={"critique_pass_threshold": 0.97, "max_revisions": 3})
    state, _, _ = asyncio.run(run_graph(Q, "competitor_brief", s))
    crits = state["critiques"]
    if len(crits) < 2:
        pytest.skip(f"revision 1 already ended the run (scores {[c['overall_score'] for c in crits]}); the fail-then-pass path did not occur")
    if state["outcome"] == "passed":
        assert crits[-1]["passed"] and not crits[0]["passed"] and state["final_revision"] >= 2
    else:
        assert not any(c["passed"] for c in crits)


# ---------------------------------------------------------------- Phase 9: cancel mid-run, two runs at once
def test_cancel_during_a_real_run_ends_cancelled_and_keeps_the_partial_trace():
    s = settings()

    async def go():
        svc = RunService.create(s)
        try:
            rid = await svc.submit(Q)
            async for _seq, ev, d in svc.bus.subscribe(rid):
                if ev == "agent_started" and d["agent"] == "verification":
                    assert await svc.cancel(rid)
                    break
            await svc.wait(rid)
            return str(rid)
        finally:
            await svc.aclose()

    rid = asyncio.run(go())
    run = db("SELECT status::text s, outcome::text o FROM research_runs WHERE id=:r", r=rid)[0]
    assert (run["s"], run["o"]) == ("cancelled", "cancelled") and not db("SELECT 1 FROM reports WHERE run_id=:r", r=rid)
    tr = db("SELECT agent::text a, status::text s FROM agent_traces WHERE run_id=:r ORDER BY step_index", r=rid)
    assert tr[0] == {"a": "retrieval", "s": "succeeded"} and tr[-1] == {"a": "finalize", "s": "succeeded"}
    assert all(t["s"] != "running" for t in tr)
    assert [e["event"] for e in db("SELECT event FROM run_events WHERE run_id=:r ORDER BY seq", r=rid)][-1] == "run_finished"


def test_two_runs_execute_at_once_without_mixing_their_data():
    s = settings().model_copy(update={"max_concurrent_runs": 2})

    async def go():
        svc = RunService.create(s)
        try:
            a = await svc.submit(Q)
            b = await svc.submit("What are the main pricing tiers of Linear, Jira and Asana in 2026?")
            await asyncio.gather(svc.wait(a), svc.wait(b))
            return str(a), str(b)
        finally:
            await svc.aclose()

    a, b = asyncio.run(go())
    for rid in (a, b):
        run = db("SELECT status::text s, total_input_tokens ti FROM research_runs WHERE id=:r", r=rid)[0]
        assert run["s"] == "completed" and run["ti"] == db("SELECT sum(prompt_tokens)::int n FROM llm_calls WHERE run_id=:r", r=rid)[0]["n"]
    ev = {r: [e["event"] for e in db("SELECT event FROM run_events WHERE run_id=:r ORDER BY seq", r=r)] for r in (a, b)}
    assert all(e[0] == "run_started" and e[-1] == "run_finished" for e in ev.values())
    ids_a = {str(x["id"]) for x in db("SELECT id FROM source_chunks WHERE run_id=:r", r=a)}
    cited_b = {str(x["chunk_id"]) for x in db("SELECT chunk_id FROM report_citations c JOIN report_revisions v ON v.id=c.revision_id WHERE v.run_id=:r", r=b)}
    assert not (ids_a & cited_b)  # run B never cites run A's chunks
    t = db("SELECT run_id::text r, min(started_at) s, max(ended_at) e FROM agent_traces WHERE run_id IN (:a, :b) GROUP BY run_id", a=a, b=b)
    assert len(t) == 2 and max(x["s"] for x in t) < min(x["e"] for x in t)  # their time ranges overlap
