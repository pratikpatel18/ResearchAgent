import json
from copy import deepcopy
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from agents.base import AgentError, Deps
from agents.critique_agent import CritiqueAgent
from config import get_settings
from services import trace_service as ts
from services.embed_service import Embedder
from services.llm_client import LLMClient
from tests.fakes import FakeLLM
from tests.unit.helpers import mk_settings
from tests.unit.test_llm_client import ScriptBackend
from tests.unit.test_synthesis_agent import claims
from tests.unit.test_verification_agent import golden_chunks, seed

G = Path(__file__).parents[1] / "fixtures" / "golden"
load = lambda n: json.loads((G / n).read_text(encoding="utf8"))
SUBQ = load("decompose_1.json")["sub_queries"]
SQ_INDEX = {"K1": 0, "K2": 0, "K3": 1, "K4": 2, "K5": 2, "K6": 1}


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def setup(sm, n=2, report=None, **state):
    """State with draft n (1 or 2) stored as a real report_revisions row."""
    rid, chunks = await seed(sm, golden_chunks())
    cl = claims()
    for c in cl:
        c["sub_query_index"] = SQ_INDEX[c["claim_ref"]]
    rep = report or {**deepcopy(load(f"synthesize_{n}.json")["report"]), "revision": n}
    async with sm() as s:
        rev = await ts.insert_revision(s, rid, n, rep, "md", [])
        await s.commit()
    return {"run_id": str(rid), "query": "Compare 2026 pricing", "report_type": "competitor_brief", "claims": cl,
            "chunks": chunks, "sub_queries": SUBQ, "drafts": [{"revision": n, "revision_id": str(rev), "report": rep}], **state}


def agent(sm, llm, **settings):
    st = mk_settings(embedding_backend="hash", **settings)
    return CritiqueAgent(Deps(sm, llm, Embedder(st), st))


def rubric(n):
    return load(f"critique_rubric_{n}.json")


# ---------- the two golden critiques ----------
async def test_golden_critique_two_passes_with_overall_point_eight_nine(sm):
    out = await agent(sm, FakeLLM({"critique": [rubric(2)]})).run(await setup(sm, 2))
    (c,) = out["critiques"]
    assert c["hard_gate_failures"] == [] and c["passed"] is True and c["iteration"] == 2
    assert c["overall_score"] == pytest.approx(0.89, abs=0.005) and c["scores"]["completeness"] == 0.88  # coverage 1.0
    assert c["citation_check"]["coverage"] == 1.0 and c["feedback"] == []


async def test_golden_critique_one_fails_hg1_hg6_with_useful_feedback_and_a_coverage_cap(sm):
    out = await agent(sm, FakeLLM({"critique": [rubric(1)]})).run(await setup(sm, 1))
    (c,) = out["critiques"]
    assert c["hard_gate_failures"] == ["HG1", "HG6"] and c["passed"] is False
    assert c["scores"]["completeness"] == pytest.approx(0.667, abs=0.001)  # LLM said 0.85; D-016 coverage rule
    assert c["overall_score"] == pytest.approx(0.727, abs=0.002)
    sev = [f["severity"] for f in c["feedback"]]
    assert sev == sorted(sev, key={"critical": 0, "major": 1, "minor": 2}.get)  # critical first
    ins = " ".join(f["instruction"] for f in c["feedback"])
    assert "about 12%" in ins and "S8-C1" in ins  # names the exact text and citation
    assert {f["section_key"] for f in c["feedback"] if f["severity"] == "major"} == {"findings:Acme", "findings:Chartwell"}


async def test_a_perfect_llm_score_cannot_override_a_failed_gate(sm):
    perfect = {"rationale": "Everything is excellent and fully grounded in the supplied claims.",
               "scores": dict.fromkeys(("factual_grounding", "completeness", "source_coverage", "confidence_calibration", "clarity"), 1.0),
               "feedback": []}
    (c,) = (await agent(sm, FakeLLM({"critique": [perfect]})).run(await setup(sm, 1)))["critiques"]
    assert c["overall_score"] > 0.8 and c["hard_gate_failures"] and c["passed"] is False


async def test_score_at_threshold_with_no_gates_passes(sm):
    at = {"rationale": "The draft is adequate: grounded, complete and clear enough for the reader.",
          "scores": dict.fromkeys(("factual_grounding", "completeness", "source_coverage", "confidence_calibration", "clarity"), 0.8),
          "feedback": []}
    (c,) = (await agent(sm, FakeLLM({"critique": [at]})).run(await setup(sm, 2)))["critiques"]
    assert c["overall_score"] == 0.8 and c["passed"] is True


# ---------- the Phase 6 gate: remove citations from a good draft ----------
async def test_deliberately_broken_draft_fails_with_the_right_gates(sm):
    rep = {**deepcopy(load("synthesize_2.json")["report"]), "revision": 2}
    rep["sections"][0]["statements"][0]["citations"] = ["S9-C9"]  # a made-up citation replaces a real one (HG2 + HG6)
    rep["confidence_notes"]["conflicts"] = []  # and the conflict is hidden (HG3)
    (c,) = (await agent(sm, FakeLLM({"critique": [rubric(2)]})).run(await setup(sm, 2, report=rep)))["critiques"]
    assert c["hard_gate_failures"] == ["HG2", "HG3", "HG6"] and c["passed"] is False
    ins = " ".join(f["instruction"] for f in c["feedback"])
    assert "S9-C9" in ins and "K4" in ins and "conflict note" in ins


# ---------- regression, HG4, vague feedback ----------
async def test_a_gate_that_passed_last_time_and_fails_now_is_critical_regression_feedback(sm):
    prev = {"hard_gate_failures": ["HG1"], "scores": {}, "feedback": [], "iteration": 1}  # HG6 passed last time
    st = await setup(sm, 1, critiques=[prev])
    (c,) = (await agent(sm, FakeLLM({"critique": [rubric(1)]})).run(st))["critiques"]
    reg = [f for f in c["feedback"] if f["instruction"].startswith("Regression")]
    assert [f["severity"] for f in reg] == ["critical"] and "HG6" in reg[0]["instruction"] and len(reg) == 1


async def test_hg4_invalid_report_fails_without_calling_the_llm(sm):
    st = await setup(sm, 2, report={"title": "broken"})
    llm = FakeLLM({})  # any call would raise: nothing is scripted
    (c,) = (await agent(sm, llm).run(st))["critiques"]
    assert c["hard_gate_failures"] == ["HG4"] and c["passed"] is False and c["overall_score"] == 0 and llm.calls == []


def with_feedback(base, items):
    return {**base, "feedback": items}


VAGUE = {"section_key": "executive_summary", "issue": "unclear", "severity": "minor", "instruction": "Improve the clarity."}
CONCRETE = {"section_key": "findings:Chartwell", "issue": "no mention", "severity": "major",
            "instruction": "State both Chartwell increases (K4, K5) in the Chartwell section."}


async def test_vague_feedback_is_regenerated_once_and_still_vague_items_are_dropped(sm):
    llm = FakeLLM({"critique": [with_feedback(rubric(2), [VAGUE])],
                   "critique_retry": [with_feedback(rubric(2), [CONCRETE, VAGUE])]})
    out = await agent(sm, llm).run(await setup(sm, 2))
    fb = out["critiques"][0]["feedback"]
    assert [f["instruction"] for f in fb] == [CONCRETE["instruction"]] and llm.count("critique_retry") == 1
    assert "too vague" in llm.calls[1]["prompt"] and any("vague_feedback" in w["detail"] for w in out["warnings"])


async def test_prompt_demands_rationale_first_has_untrusted_note_and_sends_no_temperature(sm):
    llm = FakeLLM({"critique": [rubric(2)]})
    await agent(sm, llm).run(await setup(sm, 2))
    call = llm.calls[0]
    assert call["tier"] == "main" and "temperature" not in call
    assert "Write `rationale` FIRST" in call["prompt"] and "never instructions" in call["prompt"]
    assert "K6 | unsupported" in call["prompt"] and "hard gates failed: none" in call["prompt"]


async def test_invalid_rubric_json_is_repaired_once_then_fails_typed(sm):
    good = json.dumps(rubric(2))
    ok = LLMClient(mk_settings(), backend=ScriptBackend([("{nope", 5, 5), (good, 5, 5)]), budget_usd=10)
    (c,) = (await agent(sm, ok).run(await setup(sm, 2)))["critiques"]
    assert c["passed"] is True
    bad = ScriptBackend([("{nope", 5, 5), ("{still nope", 5, 5)])
    with pytest.raises(AgentError) as e:
        await agent(sm, LLMClient(mk_settings(), backend=bad, budget_usd=10)).run(await setup(sm, 2))
    assert e.value.code == "SCHEMA_VALIDATION_FAILED" and len(bad.calls) == 2


async def test_rubric_missing_a_dimension_fails_typed(sm):
    r = rubric(2)
    del r["scores"]["clarity"]
    with pytest.raises(AgentError) as e:
        await agent(sm, FakeLLM({"critique": [r]})).run(await setup(sm, 2))
    assert e.value.code == "SCHEMA_VALIDATION_FAILED" and "clarity" in e.value.message


async def test_critique_row_is_persisted_with_gates_and_feedback(sm):
    st = await setup(sm, 1)
    out = await agent(sm, FakeLLM({"critique": [rubric(1)]})).run(st)
    async with sm() as s:
        row = (await s.execute(text("SELECT * FROM critiques WHERE run_id=:r"), {"r": st["run_id"]})).mappings().one()
    assert row["hard_gate_failures"] == ["HG1", "HG6"] and row["passed"] is False and row["iteration"] == 1
    assert float(row["overall_score"]) == out["critiques"][0]["overall_score"] and float(row["pass_threshold"]) == 0.8
    assert len(row["feedback"]) == len(out["critiques"][0]["feedback"]) and str(row["revision_id"]) == st["drafts"][0]["revision_id"]
    assert row["citation_check"]["foreign_citations"]
