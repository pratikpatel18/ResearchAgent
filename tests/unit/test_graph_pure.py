"""Routing and best-revision rules on small hand-built inputs (no LLM, no search). Real loop behaviour: tests/live/."""
import pytest

from agents.finalize_pure import pick_best
from graph.routing import route_after_critique, should_stop
from graph.workflow import build_graph
from tests.unit.helpers import mk_settings


def crit(it, score, gates=(), passed=False):
    return {"iteration": it, "overall_score": score, "hard_gate_failures": list(gates), "passed": passed}


def draft(rev):
    return {"revision": rev, "revision_id": f"r{rev}"}


def st(**kw):
    return {"iteration": 1, "max_iterations": 3, "min_score_gain": 0.01, "critiques": [crit(1, 0.7)], **kw}


def test_graph_compiles_with_the_five_nodes_in_order():
    from agents.base import Deps
    from services.embed_service import Embedder
    from services.llm_client import LLMClient

    s = mk_settings(embedding_backend="hash")
    g = build_graph(Deps(None, LLMClient(s), Embedder(s), s)).get_graph()  # type: ignore[arg-type]
    assert {n for n in g.nodes} == {"__start__", "retrieval", "verification", "synthesis", "critique", "finalize", "__end__"}
    edges = {(e.source, e.target) for e in g.edges}
    assert {("__start__", "retrieval"), ("retrieval", "verification"), ("verification", "synthesis"),
            ("synthesis", "critique"), ("critique", "synthesis"), ("critique", "finalize"), ("finalize", "__end__")} <= edges


@pytest.mark.parametrize("state,expected", [
    (st(), "synthesis"),                                             # failed, room left: revise
    (st(passed=True), "finalize"),
    (st(iteration=3), "finalize"),                                   # cap
    (st(cancelled=True), "finalize"),
    (st(budget_exceeded=True), "finalize"),
    (st(error={"code": "X", "message": "m"}), "finalize"),
    (st(iteration=2, critiques=[crit(1, 0.70), crit(2, 0.705)]), "finalize"),   # gained < min_score_gain
    (st(iteration=2, critiques=[crit(1, 0.70), crit(2, 0.65)]), "finalize"),    # got worse
    (st(iteration=2, critiques=[crit(1, 0.70), crit(2, 0.75)]), "synthesis"),   # real progress
])
def test_route_after_critique(state, expected):
    assert route_after_critique(state) == expected


def test_should_stop_flags():
    assert not should_stop({}) and should_stop({"cancelled": True}) and should_stop({"error": {"code": "E"}})


def test_best_revision_prefers_gate_clean_over_a_higher_score():
    ds = [draft(1), draft(2), draft(3)]
    cs = [crit(1, 0.70), crit(2, 0.95, gates=["HG2"]), crit(3, 0.60)]
    best, c = pick_best(ds, cs)
    assert best["revision"] == 1 and c["overall_score"] == 0.70   # rev 3 is lower, rev 2 fails a gate


def test_best_revision_ties_go_to_the_later_one_and_unreviewed_drafts_are_a_last_resort():
    assert pick_best([draft(1), draft(2)], [crit(1, 0.8), crit(2, 0.8)])[0]["revision"] == 2
    best, c = pick_best([draft(1), draft(2)], [crit(1, 0.5)])        # draft 2 never critiqued: ignored
    assert best["revision"] == 1 and c is not None
    best, c = pick_best([draft(1)], [])
    assert best["revision"] == 1 and c is None
    assert pick_best([], []) == (None, None)
