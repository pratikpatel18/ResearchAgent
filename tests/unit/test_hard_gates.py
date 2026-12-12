"""Pure gate logic on small hand-built inputs (no LLM, no search). Real-model behaviour is checked in tests/live/."""
from copy import deepcopy

import pytest

from agents.critique_pure import (
    MAX_FEEDBACK,
    apply_coverage_cap,
    decide_pass,
    deterministic_feedback,
    hard_gates,
    is_vague,
    merge_feedback,
    weighted_score,
)
from schemas.report_schema import FeedbackItem, Report
from services.embed_service import Embedder
from tests.unit.helpers import mk_settings
from tests.unit.test_citation_checker import CHUNKS, CLAIMS, base_report
from tools.citation_checker import check_citations

EMB = Embedder(mk_settings(embedding_backend="hash"))


def report() -> dict:
    return base_report()


def gates_of(raw: dict) -> list[str]:
    r = Report.model_validate(raw)
    return hard_gates(r, check_citations(r, CHUNKS, deepcopy(CLAIMS), EMB), CLAIMS)


def section(raw, key):
    return next(s for s in raw["sections"] if s["key"] == key)


def test_a_clean_report_passes_every_gate():
    assert gates_of(report()) == []


def _hg1_note(r):
    r["confidence_notes"]["conflicts"][0]["note"] = "The real figure is probably about 12%."


def _hg1_title(r):
    r["title"] = "Top 5 analytics tools in 2026"


def _hg1_cell(r):
    r["sections"].append({"key": "pricing_comparison", "title": "Pricing comparison", "statements": [], "table": [
        {"competitor": {"value": "Acme", "citations": []}, "change": {"value": "$49 to $59", "citations": []}}]})


def _hg1_limitation(r):
    r["confidence_notes"]["limitations"] = ["Acme costs $59 per month"]


@pytest.mark.parametrize("mutate", [_hg1_note, _hg1_title, _hg1_cell, _hg1_limitation])
def test_hg1_uncited_facts_in_free_text(mutate):
    r = report()
    mutate(r)
    assert gates_of(r) == ["HG1"]


def test_hg1_ignores_bare_years_and_the_standard_limitation_line():
    r = report()
    r["title"] = "SaaS analytics competitor pricing, 2026"
    r["confidence_notes"]["limitations"] = ["No verified information found on Funding history"]
    assert gates_of(r) == []


def test_hg2_unknown_citation_id():
    r = report()
    section(r, "findings:Acme Analytics")["statements"][0]["citations"].append("S99-C1")
    g = gates_of(r)
    assert "HG2" in g and set(g) <= {"HG2", "HG6"}  # an id nobody retrieved is also outside the claim's evidence
    section(r, "findings:Acme Analytics")["statements"][0]["citations"].remove("S99-C1")
    assert gates_of(r) == []


def test_hg3_hidden_conflict():
    r = report()
    notes = r["confidence_notes"]["conflicts"]
    r["confidence_notes"]["conflicts"] = []
    assert gates_of(r) == ["HG3"]
    r["confidence_notes"]["conflicts"] = notes
    assert gates_of(r) == []


def test_hg5_unsupported_claim_leak_by_reference_and_by_paraphrase():
    r = report()
    section(r, "findings:Brightlytics")["statements"][0]["claim_refs"] = ["K3", "K6"]  # K6 is unsupported
    assert "HG5" in gates_of(r)
    r2 = report()
    section(r2, "findings:Brightlytics")["statements"][0]["text"] = "Brightlytics is shutting down."  # K6's words, refs K3
    assert gates_of(r2) == ["HG5"]


def test_hg6_citation_outside_the_claims_evidence():
    r = report()
    section(r, "findings:Brightlytics")["statements"][0]["citations"] = ["S3-C1", "S8-C1"]
    assert gates_of(r) == ["HG6"]


def test_hg7_wrong_label():
    r = report()
    section(r, "findings:Brightlytics")["statements"][0]["confidence_label"] = "verified"  # K3 is low_confidence
    assert gates_of(r) == ["HG7"]


# ---------- score, pass rule, feedback ----------
def test_overall_is_the_weighted_sum_and_completeness_is_capped_by_coverage():
    s = {"factual_grounding": 0.92, "completeness": 0.88, "source_coverage": 0.85, "confidence_calibration": 0.90, "clarity": 0.88}
    assert weighted_score(s) == pytest.approx(0.89, abs=0.0005)  # WALKTHROUGH section 11
    capped = apply_coverage_cap({**s, "completeness": 0.85}, 0.6)
    assert capped["completeness"] == 0.6 and apply_coverage_cap(s, 1.0)["completeness"] == 0.88
    assert weighted_score({k: 1.0 for k in s}) == 1.0 and weighted_score({k: 0.0 for k in s}) == 0.0


def test_a_high_score_cannot_override_a_failed_gate_and_the_threshold_is_inclusive():
    assert decide_pass(0.99, ["HG6"], 0.80) is False
    assert decide_pass(0.80, [], 0.80) is True and decide_pass(0.799, [], 0.80) is False


def test_deterministic_findings_become_valid_concrete_feedback():
    raw = report()
    raw["confidence_notes"]["conflicts"][0]["note"] = "The real figure is probably about 12%."
    section(raw, "findings:Brightlytics")["statements"][0]["citations"] = ["S3-C1", "S8-C1"]
    r = Report.model_validate(raw)
    chk = check_citations(r, CHUNKS, CLAIMS, EMB)
    fb = deterministic_feedback(r, chk, CLAIMS, [("findings:Acme", "Acme")], regressions=["HG7"])
    sev = [f.severity for f in fb]
    assert all(isinstance(f, FeedbackItem) and not is_vague(f.instruction) for f in fb)
    assert any("about 12%" in f.instruction for f in fb) and any("S8-C1" in f.instruction for f in fb)
    assert any(f.section_key == "findings:Acme" and f.severity == "major" for f in fb)
    assert any(f.instruction.startswith("Regression: HG7") for f in fb) and "critical" in sev


@pytest.mark.parametrize("text,vague", [
    ("Improve clarity.", True), ("Add more detail", True), ("Make it better and shorter", True), ("Expand", True),
    ("Remove 'about 12%' from the Chartwell conflict note.", False),
    ("Add a Chartwell section that states both increases (K4, K5).", False),
    ("Replace S8-C1 with S3-C1 in the Brightlytics statement", False),
    ("Shorten the executive_summary to three statements", False),
])
def test_vague_feedback_detection(text, vague):
    assert is_vague(text) is vague


def test_merge_feedback_puts_critical_first_dedupes_and_caps():
    mk = lambda i, sev: FeedbackItem(section_key=f"s{i}", issue="x", severity=sev, instruction=f"Fix K{i} in section s{i} now")
    det = [mk(1, "critical")]
    llm = [mk(1, "critical"), mk(2, "minor"), mk(3, "major")] + [mk(i, "minor") for i in range(10, 30)]
    out = merge_feedback(det, llm)
    assert len(out) == MAX_FEEDBACK and out[0].severity == "critical" and [f.severity for f in out][1] == "major"
    assert sum(1 for f in out if f.instruction == "Fix K1 in section s1 now") == 1
