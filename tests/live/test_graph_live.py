"""The real graph on real runs (no fakes). Needs Gemini + Tavily keys; run with `pytest -m live`."""
import asyncio

import pytest

from agents.finalize_pure import pick_best
from config import get_settings
from scripts.run_graph import run_graph
from tests.live.conftest import db

pytestmark = pytest.mark.live
Q = "Compare 2026 pricing of Notion, Coda and Airtable"


def need_keys():
    s = get_settings()
    if not s.gemini_api_key.get_secret_value() or not s.tavily_api_key.get_secret_value():
        pytest.skip("live tests need GEMINI_API_KEY and TAVILY_API_KEY in .env")
    return s


@pytest.fixture(scope="module")
def looped():
    """A pass threshold nobody reaches (1.01; model_copy skips validation) forces the revision loop to run to its cap: loop, cap and best-revision rule."""
    s = need_keys().model_copy(update={"critique_pass_threshold": 1.01, "max_revisions": 2})
    state, llm, rid = asyncio.run(run_graph(Q, "competitor_brief", s))
    return {"state": state, "llm": llm, "rid": str(rid), "max": 2}


def test_the_loop_stops_at_the_cap_with_best_effort_and_keeps_every_revision(looped):
    st, rid = looped["state"], looped["rid"]
    assert st["outcome"] == "best_effort" and not st.get("error")
    n = len(st["drafts"])
    assert 1 <= n <= looped["max"] and len(st["critiques"]) == n
    revs = db("SELECT revision FROM report_revisions WHERE run_id=:r ORDER BY revision", r=rid)
    assert [r["revision"] for r in revs] == list(range(1, n + 1))
    assert len(db("SELECT 1 FROM critiques WHERE run_id=:r", r=rid)) == n
    run = db("SELECT * FROM research_runs WHERE id=:r", r=rid)[0]
    assert (run["status"], run["outcome"], run["iterations_used"], run["error_code"]) == ("completed", "best_effort", n, None)
    assert run["passed_critique"] is False and run["completed_at"] is not None and run["duration_ms"] > 0


def test_the_final_report_is_the_best_revision_by_the_gates_then_score_rule(looped):
    st, rid = looped["state"], looped["rid"]
    best, crit = pick_best(st["drafts"], st["critiques"])
    (rep,) = db("SELECT r.revision_id, r.overall_score, r.outcome::text o, v.revision FROM reports r "
                "JOIN report_revisions v ON v.id = r.revision_id WHERE r.run_id=:r", r=rid)
    assert str(rep["revision_id"]) == best["revision_id"] and rep["revision"] == st["final_revision"] == best["revision"]
    assert float(rep["overall_score"]) == pytest.approx(crit["overall_score"], abs=1e-3) and rep["o"] == "best_effort"
    run = db("SELECT final_score FROM research_runs WHERE id=:r", r=rid)[0]
    assert float(run["final_score"]) == pytest.approx(crit["overall_score"], abs=1e-3)


def test_a_revision_answers_every_feedback_item_of_the_critique_before_it(looped):
    st = looped["state"]
    if len(st["drafts"]) < 2:
        pytest.skip("the loop stopped after one revision (no revision to check)")
    assert len(st["drafts"][1]["changes_made"]) == len(st["critiques"][0]["feedback"]) > 0
    assert st["drafts"][1]["revision"] == 2 and st["critiques"][1]["iteration"] == 2


def test_traces_are_ordered_closed_and_the_ledger_matches_the_run_totals(looped):
    st, rid, llm = looped["state"], looped["rid"], looped["llm"]
    tr = db("SELECT step_index, agent::text a, status::text s FROM agent_traces WHERE run_id=:r ORDER BY step_index", r=rid)
    n = len(st["drafts"])
    assert [t["a"] for t in tr] == ["retrieval", "verification", *["synthesis", "critique"] * n, "finalize"]
    assert [t["step_index"] for t in tr] == list(range(1, len(tr) + 1)) and all(t["s"] == "succeeded" for t in tr)
    run = db("SELECT total_input_tokens ti, total_output_tokens tout FROM research_runs WHERE id=:r", r=rid)[0]
    assert (run["ti"], run["tout"]) == (llm.tokens_in, llm.tokens_out) and llm.tokens_in > 0


def test_cancel_before_the_first_step_ends_cancelled_with_no_report_and_no_llm_call():
    s = need_keys()
    st, llm, rid = asyncio.run(run_graph(Q, "competitor_brief", s, cancel_first=True))
    run = db("SELECT status::text s, outcome::text o FROM research_runs WHERE id=:r", r=str(rid))[0]
    assert (run["s"], run["o"]) == ("cancelled", "cancelled") and st["outcome"] == "cancelled"
    assert not db("SELECT 1 FROM reports WHERE run_id=:r", r=str(rid)) and llm.calls == 0
    assert [t["agent"] for t in db("SELECT agent::text agent FROM agent_traces WHERE run_id=:r", r=str(rid))] == ["finalize"]


def test_timeout_before_any_draft_fails_with_timeout_and_leaves_no_running_trace():
    s = need_keys().model_copy(update={"run_timeout_seconds": 2})
    _, _, rid = asyncio.run(run_graph(Q, "competitor_brief", s))
    run = db("SELECT status::text s, outcome::text o, error_code FROM research_runs WHERE id=:r", r=str(rid))[0]
    assert (run["s"], run["o"], run["error_code"]) == ("failed", "failed", "TIMEOUT")
    assert not db("SELECT 1 FROM reports WHERE run_id=:r", r=str(rid))
    tr = db("SELECT agent::text a, status::text s FROM agent_traces WHERE run_id=:r ORDER BY step_index", r=str(rid))
    assert tr[-1] == {"a": "finalize", "s": "succeeded"} and all(t["s"] != "running" for t in tr)


def test_budget_exceeded_before_any_draft_fails_with_budget_exceeded():
    """A tiny cost cap (with prices set so cost is measured) stops the run at its first LLM calls."""
    s = need_keys().model_copy(update={"run_max_cost_usd": 0.0005, "price_in_per_mtok": 1.0, "price_out_per_mtok": 2.0,
                                       "price_fast_in_per_mtok": 1.0, "price_fast_out_per_mtok": 2.0})
    st, _, rid = asyncio.run(run_graph(Q, "competitor_brief", s))
    run = db("SELECT status::text s, outcome::text o, error_code FROM research_runs WHERE id=:r", r=str(rid))[0]
    assert (run["s"], run["o"], run["error_code"]) == ("failed", "failed", "BUDGET_EXCEEDED")
    assert any(w["code"] == "BUDGET_EXCEEDED" for w in st["warnings"]) and not db("SELECT 1 FROM reports WHERE run_id=:r", r=str(rid))
