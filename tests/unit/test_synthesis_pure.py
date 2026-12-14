"""Pure synthesis logic on small hand-built inputs (no LLM, no search). Real-model behaviour is checked in tests/live/."""
from pathlib import Path

import yaml

from agents.synthesis_pure import compact_draft, entity_of, plan_sections, sanitize
from schemas.llm_schema import SynthesisDraft
from schemas.report_schema import Report
from tools.report_markdown import render_markdown

TEMPLATES = yaml.safe_load((Path(__file__).parents[2] / "config" / "templates.yaml").read_text(encoding="utf8"))


def claim(ref, status, text, subject, predicate, value, unit, allowed, group=None, contra=None):
    ev = [{"chunk_ref": c, "stance": "supports", "extracted_value": value} for c in allowed if c != contra]
    if contra:
        ev.append({"chunk_ref": contra, "stance": "contradicts", "extracted_value": "10%"})
    return {"claim_ref": ref, "status": status, "text": text, "subject": subject, "predicate": predicate, "value": value,
            "unit": unit, "allowed_citations": allowed, "conflict_group_id": group, "evidence": ev}


CLAIMS = [
    claim("K1", "verified", "Acme Pro costs $59 per month.", "Acme Pro", "price", "59", "USD/month", ["S1-C1", "S2-C1"]),
    claim("K2", "low_confidence", "Acme Pro cost $49 per month in Q3 2025.", "Acme Pro", "price", "49", "USD/month", ["S4-C1"]),
    claim("K3", "low_confidence", "Brightlytics added a free tier.", "Brightlytics free tier", "launch", None, None, ["S3-C1"]),
    claim("K4", "conflicting", "Chartwell raised prices 15%.", "Chartwell", "price_change", "15", "percent", ["S5-C1", "S6-C1"], "G1", "S6-C1"),
    claim("K5", "conflicting", "Chartwell raised prices 10%.", "Chartwell", "price_change", "10", "percent", ["S6-C1", "S5-C1"], "G1", "S5-C1"),
    claim("K6", "unsupported", "Brightlytics is shutting down.", "Brightlytics", "status", None, None, []),
]


def st(text, refs, cites, label="verified"):
    return {"text": text, "citations": cites, "claim_refs": refs, "confidence_label": label}


def draft(**over):
    d = {"title": "Pricing brief", "executive_summary": {"key": "executive_summary", "title": "Executive summary",
                                                           "statements": [st("Acme Pro costs $59 per month.", ["K1"], ["S1-C1"])]},
         "sections": [{"key": "findings:Acme", "title": "Acme", "statements": [st("Acme Pro costs $59 per month.", ["K1"], ["S1-C1"])]}],
         "confidence_notes": {"conflicts": [], "low_confidence": [], "limitations": []}, "changes_made": []}
    return SynthesisDraft.model_validate({**d, **over})


def plan(rtype="competitor_brief", claims=CLAIMS):
    return plan_sections(TEMPLATES, rtype, claims)


def test_entity_of():
    assert [entity_of(x) for x in ("Acme Analytics Pro plan", "Heap's Pro plan", "Mixpanel")] == ["Acme", "Heap", "Mixpanel"]


def test_each_report_type_has_its_own_section_set():
    keys = lambda t, c=CLAIMS: [s["key"] for s in plan(t, c)]
    assert keys("competitor_brief") == ["findings:Acme", "findings:Brightlytics", "findings:Chartwell",
                                        "pricing_comparison", "market_notes"]
    assert keys("sales_call_prep") == ["company_overview", "funding_history", "recent_news", "likely_pain_points"]
    assert keys("regulatory_summary") == ["applicable_regulations", "obligations", "effective_dates", "open_questions"]
    assert "open_questions" not in keys("regulatory_summary", [c for c in CLAIMS if c["status"] == "verified"])


def test_pricing_table_only_with_two_numeric_pricing_competitors():
    one = [c for c in CLAIMS if c["claim_ref"] in ("K1", "K2", "K3")]  # Brightlytics has no price
    assert "pricing_comparison" not in [s["key"] for s in plan(claims=one)]
    assert "pricing_comparison" in [s["key"] for s in plan()]
    clean, fixes = sanitize(draft(sections=[{"key": "pricing_comparison", "title": "Pricing", "statements": [
        st("Acme Pro costs $59 per month.", ["K1"], ["S1-C1"])]}]), one, plan(claims=one))
    assert clean.sections == [] and any("template" in f for f in fixes)


def test_unsupported_unknown_labels_and_foreign_citations():
    d = draft(sections=[{"key": "findings:Acme", "title": "Acme", "statements": [
        st("Brightlytics is shutting down soon.", ["K6"], ["S8-C1"]),  # unsupported -> dropped
        st("Made up claim about nothing at all.", ["K99"], ["S1-C1"]),  # unknown ref -> dropped
        st("Acme Pro cost $49 per month in Q3 2025.", ["K2"], ["S4-C1"], "verified"),  # label forced to weakest
        st("Acme Pro costs $59 per month in 2026.", ["K1"], ["S9-C9"]),  # only foreign citations -> dropped
        st("Acme Pro costs $59 per month, up from $49.", ["K1", "K2"], ["S1-C1", "S4-C1", "S8-C1"], "verified")]}])
    clean, fixes = sanitize(d, CLAIMS, plan())
    sts = clean.sections[0].statements
    assert [s.claim_refs for s in sts] == [["K2"], ["K1", "K2"]]
    assert sts[0].confidence_label == sts[1].confidence_label == "low_confidence"
    assert sts[1].citations == ["S1-C1", "S4-C1"] and fixes


def test_missing_conflict_note_is_added_with_both_sides_and_lone_conflict_cites_the_other_source():
    clean, fixes = sanitize(draft(), CLAIMS, plan())
    (note,) = clean.confidence_notes.conflicts
    assert {r for p in note.positions for r in p.claim_refs} == {"K4", "K5"} and any("conflict note" in f for f in fixes)
    lone = [dict(c, conflict_group_id=None) if c["claim_ref"] == "K4" else c for c in CLAIMS if c["claim_ref"] in ("K1", "K4")]
    pos = sanitize(draft(), lone, plan(claims=lone))[0].confidence_notes.conflicts[0].positions
    assert len(pos) == 2 and pos[1].citations == ["S6-C1"] and "10%" in pos[1].text


def test_executive_summary_trimmed_to_150_words():
    long = " ".join(["word"] * 80)
    sts = [st(f"Acme Pro costs $59 per month {long}.", ["K1"], ["S1-C1"]) for _ in range(3)]
    clean, fixes = sanitize(draft(executive_summary={"key": "executive_summary", "title": "x", "statements": sts}), CLAIMS, plan())
    assert sum(len(s.text.split()) for s in clean.executive_summary.statements) <= 150 and "trimmed" in " ".join(fixes)


def test_required_sections_without_claims_become_limitations():
    d = draft(sections=[{"key": "company_overview", "title": "Company overview", "statements": [st("Acme Pro costs $59 per month.", ["K1"], ["S1-C1"])]}])
    clean, _ = sanitize(d, CLAIMS, plan("sales_call_prep"))
    assert clean.confidence_notes.limitations == [f"No verified information found on {t}" for t in
                                                  ("Funding history", "Recent news", "Likely pain points")]


def test_markdown_shows_citations_labels_conflicts_and_sources():
    d = draft(sections=[{"key": "findings:Brightlytics", "title": "Brightlytics",
                         "statements": [st("One source reports a free tier.", ["K3"], ["S3-C1"], "low_confidence")]},
                        {"key": "pricing_comparison", "title": "Pricing", "statements": [], "table": [
                            {"competitor": {"value": "Acme", "citations": ["S1-C1"]}}]}])
    clean, _ = sanitize(d, CLAIMS, plan())
    rep = Report.model_validate({**clean.model_dump(), "query": "q query", "report_type": "competitor_brief",
                                 "generated_at": "2026-12-12", "revision": 1, "sources": [
                                     {"source_ref": "S1", "title": "T", "url": None, "domain": "internal", "origin": "internal",
                                      "retrieved_at": "2026-12-12"}]})
    md = render_markdown(rep)
    assert md.startswith("# Pricing brief") and "[S1-C1]" in md and "*(low confidence)*" in md
    assert "**Conflict:" in md and "| competitor |" in md and "## Sources" in md


def test_compact_draft_keeps_every_reference_and_shortens_repeats():
    st = {"text": "Acme Pro costs $59 per month.", "citations": ["S1-C1"], "claim_refs": ["K1"], "confidence_label": "verified"}
    st2 = {"text": "Acme Pro costs $708 per year.", "citations": ["S2-C1"], "claim_refs": ["K2"], "confidence_label": "conflicting"}
    d = {"title": "Acme pricing", "executive_summary": {"key": "executive_summary", "title": "Summary", "statements": [st]},
         "sections": [{"key": "pricing", "title": "Pricing", "statements": [st2],
                       "table": [{"competitor": {"value": "Acme", "citations": []}, "price": {"value": "$59", "citations": ["S1-C1"]}}]}],
         "confidence_notes": {"conflicts": [{"topic": "Acme price", "positions": [st, st2], "note": ""}],
                              "low_confidence": [st2], "limitations": ["Only two sources."]}}
    out = compact_draft(d)
    assert out.count("Acme Pro costs $59 per month.") == 1 and out.count("Acme Pro costs $708 per year.") == 1
    assert out.count("(same text as above) {cite S2-C1; claims K2; conflicting}") == 2  # the conflict side and low_confidence
    for piece in ("[pricing] Pricing", "price: $59 (S1-C1)", "conflict: Acme price", "limitation: Only two sources.", "low_confidence:"):
        assert piece in out
    import json
    assert len(out) < len(json.dumps({k: d[k] for k in ("title", "executive_summary", "sections", "confidence_notes")}))
