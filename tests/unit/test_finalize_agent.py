"""FinalizeAgent closes every run. It makes no LLM call, so it is tested on the real drafts and critiques of the
recorded demo run (db/seed), written into a fresh run in the real database."""
import json

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from agents.base import Deps
from agents.finalize_agent import FinalizeAgent
from config import get_settings
from scripts.seed_demo_data import SEED
from services import trace_service as ts
from services.embed_service import Embedder
from services.llm_client import LLMClient
from tests.unit.helpers import mk_settings

T = json.loads(SEED.read_text(encoding="utf8"))["tables"]
REVS = sorted(T["report_revisions"], key=lambda r: r["revision"])  # revision 1 failed (0.786), revision 2 passed (0.941)
CRITS = {c["iteration"]: {"iteration": c["iteration"], "overall_score": float(c["overall_score"]), "passed": c["passed"],
                          "hard_gate_failures": c["hard_gate_failures"], "feedback": c["feedback"]}
         for c in T["critiques"]}


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def run_with_drafts(sm, revisions):
    async with sm() as s:
        rid = await ts.create_run(s, "finalize test: " + T["research_runs"][0]["query"])
        drafts = []
        for r in revisions:
            vid = await ts.insert_revision(s, rid, r["revision"], r["content"], r["markdown"], [])
            drafts.append({"revision_id": str(vid), "revision": r["revision"], "report": r["content"],
                           "markdown": r["markdown"]})
        await s.commit()
    return rid, drafts


async def finalize(sm, rid, **state):
    agent = FinalizeAgent(Deps(sm, LLMClient(mk_settings()), Embedder(mk_settings(embedding_backend="hash")),
                               mk_settings()))
    out = await agent.run({"run_id": str(rid), "query": "q", "iteration": 2, **state})
    async with sm() as s:
        run = (await s.execute(text("SELECT status, outcome, error_code, final_score, passed_critique, warnings "
                                    "FROM research_runs WHERE id = :r"), {"r": rid})).mappings().one()
        report = (await s.execute(text("SELECT r.overall_score, v.revision FROM reports r JOIN report_revisions v "
                                       "ON v.id = r.revision_id WHERE r.run_id = :r"), {"r": rid})).first()
        await s.execute(text("DELETE FROM research_runs WHERE id = :r"), {"r": rid})
        await s.commit()
    return out, run, report


async def test_the_real_loop_keeps_the_passing_second_revision(sm):
    rid, drafts = await run_with_drafts(sm, REVS)
    out, run, report = await finalize(sm, rid, drafts=drafts, critiques=[CRITS[1], CRITS[2]])
    assert (run["status"], run["outcome"], run["passed_critique"]) == ("completed", "passed", True)
    assert float(run["final_score"]) == pytest.approx(0.941) and float(report[0]) == pytest.approx(0.941) and report[1] == 2
    assert out["final_revision"] == 2 and out["outcome"] == "passed" and out["final_report"]["title"]


async def test_only_a_failed_critique_is_best_effort_and_a_carried_error_becomes_a_warning(sm):
    rid, drafts = await run_with_drafts(sm, REVS[:1])
    out, run, report = await finalize(sm, rid, drafts=drafts, critiques=[CRITS[1]],
                                      error={"code": "TIMEOUT", "message": "run exceeded 3600s"})
    assert (run["status"], run["outcome"], run["passed_critique"]) == ("completed", "best_effort", False)
    assert report[1] == 1 and {"code": "TIMEOUT", "detail": "run exceeded 3600s"} in run["warnings"]
    assert out["final_revision"] == 1 and out["passed"] is False


async def test_a_draft_never_critiqued_is_returned_with_a_warning(sm):
    rid, drafts = await run_with_drafts(sm, REVS[:1])
    out, run, report = await finalize(sm, rid, drafts=drafts, critiques=[])
    assert run["outcome"] == "best_effort" and run["final_score"] is None and report is not None
    assert [w["code"] for w in out["warnings"]] == ["unreviewed_draft"]


@pytest.mark.parametrize(("state", "code", "message_part"), [
    ({"error": {"code": "LLM_FAILURE", "message": "model unavailable"}}, "LLM_FAILURE", None),
    ({"budget_exceeded": True}, "BUDGET_EXCEEDED", None),
    ({}, "INTERNAL_ERROR", None),
])
async def test_no_draft_fails_the_run_with_the_right_code(sm, state, code, message_part):
    rid, _ = await run_with_drafts(sm, [])
    out, run, report = await finalize(sm, rid, drafts=[], critiques=[], **state)
    assert (run["status"], run["outcome"], run["error_code"]) == ("failed", "failed", code) and report is None
    assert out["final_report"] is None and out["passed"] is False


async def test_a_cancel_closes_the_run_cancelled_without_a_report_even_with_a_passing_draft(sm):
    rid, drafts = await run_with_drafts(sm, REVS)
    out, run, report = await finalize(sm, rid, drafts=drafts, critiques=[CRITS[1], CRITS[2]], cancelled=True)
    assert (run["status"], run["outcome"]) == ("cancelled", "cancelled") and report is None
    assert out["final_report"] is None
