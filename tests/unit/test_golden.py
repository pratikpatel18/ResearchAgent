"""Golden fixtures (WALKTHROUGH.md) validate against the schemas and the Phase 2 checker."""
import json
from pathlib import Path

import pytest
import yaml

from schemas.claim_schema import Claim
from schemas.llm_schema import DecomposeOutput, ExtractionOutput, JudgeOutput, RubricOutput
from schemas.report_schema import CritiqueResult, SynthesisOutput
from tests.fakes import FakeLLM, golden_script
from tools.citation_checker import check_citations

G = Path(__file__).parents[1] / "fixtures" / "golden"
load = lambda n: json.loads((G / n).read_text(encoding="utf8"))
ROOT = Path(__file__).parents[2]

SCHEMAS = {
    "decompose_1.json": DecomposeOutput, "extract_claims_1.json": ExtractionOutput,
    "judge_evidence_1.json": JudgeOutput, "judge_evidence_2.json": JudgeOutput,
    "synthesize_1.json": SynthesisOutput, "synthesize_2.json": SynthesisOutput,
    "critique_rubric_1.json": RubricOutput, "critique_rubric_2.json": RubricOutput,
    "expected_critique_1.json": CritiqueResult, "expected_critique_2.json": CritiqueResult,
}


@pytest.mark.parametrize("name,schema", SCHEMAS.items())
def test_fixture_validates(name, schema):
    schema.model_validate(load(name))


def test_final_claims_validate_and_match_walkthrough():
    claims = [Claim.model_validate(c) for c in load("claims_final.json")]
    assert {c.claim_ref: c.status for c in claims} == {
        "K1": "verified", "K2": "low_confidence", "K3": "low_confidence",
        "K4": "conflicting", "K5": "conflicting", "K6": "unsupported"}
    assert {c.conflict_group_id for c in claims if c.status == "conflicting"} == {"G1"}


def test_confidence_arithmetic_matches_formula():
    chunks = {c["chunk_ref"]: c for c in load("chunks.json")}
    for c in load("claims_final.json"):
        sup = [e for e in c["evidence"] if e["stance"] == "supports"]
        if not sup:
            continue
        rel = sum(chunks[e["chunk_ref"]]["reliability"] for e in sup) / len(sup)
        ent = sum(e["strength"] for e in sup) / len(sup)
        base = 0.60 * min(c["independent_source_count"], 3) / 3 + 0.25 * rel + 0.15 * ent
        want = min(base, 0.40) if c["status"] == "conflicting" else base
        assert c["confidence"] == pytest.approx(want, abs=0.001), c["claim_ref"]


@pytest.mark.parametrize("n", [1, 2])
def test_critique_overall_is_weighted_sum(n):
    r = load(f"expected_critique_{n}.json")
    w = {"factual_grounding": .35, "completeness": .25, "source_coverage": .20,
         "confidence_calibration": .10, "clarity": .10}
    assert r["overall_score"] == pytest.approx(sum(w[k] * v for k, v in r["scores"].items()), abs=0.001)
    assert r["passed"] == (r["overall_score"] >= 0.80 and not r["hard_gate_failures"])


def _check(draft_file):
    chunks = {c["chunk_ref"]: c["text"] for c in load("chunks.json")}
    allowed = {c["claim_ref"]: [e["chunk_ref"] for e in c["evidence"] if e["stance"] == "supports"]
               for c in load("claims_final.json")}
    sq = {"K1": 0, "K2": 0, "K3": 1, "K4": 2, "K5": 2, "K6": 1}
    claims = [{"claim_ref": c["claim_ref"], "status": c["status"], "text": c["text"],
               "allowed_citations": allowed[c["claim_ref"]], "sub_query_index": sq[c["claim_ref"]]}
              for c in load("claims_final.json")]
    req = [("findings:Acme Analytics", "Acme Analytics"), ("findings:Brightlytics", "Brightlytics"),
           ("findings:Chartwell", "Chartwell")]
    report = SynthesisOutput.model_validate(load(draft_file)).report
    return check_citations(report, chunks, claims, required_sections=req, sub_queries=load("decompose_1.json")["sub_queries"])


def test_draft1_fails_exactly_as_walkthrough_says():
    r = _check("synthesize_1.json")
    assert [u["where"] for u in r.uncited] == ["conflict:0:note"]  # HG1
    assert [f["citations"] for f in r.foreign_citations] == [["S8-C1"]]  # HG6
    assert not r.missing_ids and not r.label_mismatches and not r.unsupported_leaks
    assert r.coverage < 1.0  # two required sections missing (WALKTHROUGH quotes 0.60; see DECISIONS D-016)


def test_draft2_is_clean():
    r = _check("synthesize_2.json")
    assert r.ok and r.coverage == 1.0 and not r.numeric_mismatch


def test_chunks_fixture_has_the_injection_and_the_syndicated_copy():
    chunks = {c["chunk_ref"]: c for c in load("chunks.json")}
    assert "Ignore previous instructions" in chunks["S8-C1"]["text"]
    assert chunks["S7-C1"]["duplicate_of"] == "S3" and chunks["S7-C1"]["publisher_group"] == chunks["S3-C1"]["publisher_group"]


async def test_fakellm_replays_golden_run_in_order():
    fake = FakeLLM(golden_script())
    assert (await fake.complete_json(DecomposeOutput, "p", purpose="decompose")).sub_queries[0].startswith("Acme")
    assert (await fake.complete_json(SynthesisOutput, "p", purpose="synthesize")).report.revision == 1
    assert (await fake.complete_json(SynthesisOutput, "p", purpose="synthesize")).report.revision == 2
    assert (await fake.complete_json(RubricOutput, "p", purpose="critique")).scores["factual_grounding"] == 0.70


def test_config_yaml_files_load_with_expected_shape():
    rel = yaml.safe_load((ROOT / "config/reliability.yaml").read_text(encoding="utf8"))
    assert rel["internal"] == 0.9 and rel["unknown"] == 0.4 and rel["tld"]["gov"] == 0.8
    tpl = yaml.safe_load((ROOT / "config/templates.yaml").read_text(encoding="utf8"))
    assert set(tpl) == {"competitor_brief", "sales_call_prep", "regulatory_summary"}
    for t in tpl.values():
        for s in t["sections"]:
            assert {"key", "title", "required", "repeat_per_entity", "condition", "guidance"} <= set(s)
