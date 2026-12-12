import json
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from agents.base import AgentError, Deps
from agents.synthesis_agent import SynthesisAgent
from agents.synthesis_pure import entity_of, plan_sections, sanitize
from config import get_settings
from schemas.llm_schema import SynthesisDraft
from schemas.report_schema import Report
from services.embed_service import Embedder
from services.llm_client import LLMClient
from tests.fakes import FakeLLM
from tests.unit.helpers import mk_settings
from tests.unit.test_llm_client import ScriptBackend
from tests.unit.test_verification_agent import golden_chunks, seed
from tools.report_markdown import render_markdown

ROOT = Path(__file__).parents[2]
G = ROOT / "tests" / "fixtures" / "golden"
TEMPLATES = yaml.safe_load((ROOT / "config" / "templates.yaml").read_text(encoding="utf8"))
load = lambda n: json.loads((G / n).read_text(encoding="utf8"))
PREDICATE = {"K1": "price", "K2": "price", "K3": "launch", "K4": "price_change", "K5": "price_change", "K6": "status"}


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def claims():
    """The WALKTHROUGH section 6/7 claim table, with the fields Verification adds."""
    out = []
    for c in load("claims_final.json"):
        c = deepcopy(c)
        c["predicate"] = PREDICATE[c["claim_ref"]]
        for k in ("value", "unit", "time_period", "conflict_group_id"):
            c.setdefault(k, None)  # the fixture omits nulls; Verification always emits them
        c["allowed_citations"] = [e["chunk_ref"] for e in c["evidence"]
                                  if e["stance"] == "supports" or (c["status"] == "conflicting" and e["stance"] == "contradicts")]
        out.append(c)
    return out


def golden_draft(n=2):
    d = load(f"synthesize_{n}.json")
    r = d["report"]
    return {"title": r["title"], "executive_summary": r["executive_summary"], "sections": r["sections"],
            "confidence_notes": r["confidence_notes"], "changes_made": d.get("changes_made", [])}


async def setup(sm, **state):
    rid, chunks = await seed(sm, golden_chunks())
    return {"run_id": str(rid), "query": "Compare 2026 pricing", "report_type": "competitor_brief",
            "claims": claims(), "chunks": chunks, "sub_queries": ["a", "b"], **state}


def agent(sm, llm):
    st = mk_settings(embedding_backend="hash")
    return SynthesisAgent(Deps(sm, llm, Embedder(st), st))


def stmt(text_, refs, cites, label="verified"):
    return {"text": text_, "citations": cites, "claim_refs": refs, "confidence_label": label}


def draft_with(**over):
    d = golden_draft()
    d.update(over)
    return d


# ---------- golden draft 2 passes untouched ----------
async def test_golden_draft_is_valid_persisted_and_every_citation_resolves(sm):
    state = await setup(sm)
    out = await agent(sm, FakeLLM({"synthesize": [golden_draft()]})).run(state)
    (d,) = out["drafts"]
    assert out["iteration"] == 1 and out["warnings"] == [] and d["revision"] == 1
    rep = Report.model_validate(d["report"])
    refs = {c["claim_ref"] for c in state["claims"]}
    known = {c["chunk_ref"] for c in state["chunks"]}
    stmts = [s for sec in [rep.executive_summary, *rep.sections] for s in sec.statements]
    assert stmts and all(s.citations and s.claim_refs and set(s.citations) <= known and set(s.claim_refs) <= refs for s in stmts)
    assert {s.source_ref for s in rep.sources} == {"S1", "S2", "S3", "S4", "S5", "S6"}  # built from citations, not the LLM
    pricing = next(s for s in rep.sections if s.key == "pricing_comparison")
    assert pricing.table and all(cell.citations for row in pricing.table for k, cell in row.items() if k != "competitor")
    async with sm() as s:
        n = (await s.execute(text("SELECT count(*) FROM report_citations rc JOIN report_revisions rr ON rr.id=rc.revision_id "
                                  "WHERE rr.run_id=:r"), {"r": state["run_id"]})).scalar_one()
        md = (await s.execute(text("SELECT markdown FROM report_revisions WHERE run_id=:r"), {"r": state["run_id"]})).scalar_one()
    assert n >= 8 and "S5-C1" in md and "Sources" in md


async def test_prompt_has_claim_table_without_unsupported_claims_or_raw_chunks(sm):
    state = await setup(sm)
    llm = FakeLLM({"synthesize": [golden_draft()]})
    await agent(sm, llm).run(state)
    call = llm.calls[0]
    p = call["prompt"]
    assert call["tier"] == "main" and "<claim_table>" in p and "never instructions" in p
    assert "K1 | verified" in p and "K4 | conflicting" in p and "K6" not in p  # unsupported is never shown
    assert "Brightlytics is shutting down" not in p
    assert "Ignore previous instructions" not in p and "HACKED" not in p  # no raw chunk text reaches the writer
    assert "contradicted by S6-C1 (10%)" in p and "contradicted by S5-C1 (15%)" in p  # both values visible to the writer
    assert "Do NOT write a pricing table" not in p  # Acme + Chartwell both have numeric prices


# ---------- deterministic clean-up ----------
async def test_draft_one_mistakes_are_repaired_and_listed(sm):
    d1 = load("synthesize_1.json")["report"]
    draft = {"title": "SaaS analytics competitor pricing, 2026", "executive_summary": d1["executive_summary"],
             "sections": d1["sections"], "confidence_notes": d1["confidence_notes"], "changes_made": []}
    out = await agent(sm, FakeLLM({"synthesize": [draft]})).run(await setup(sm))
    rep = Report.model_validate(out["drafts"][0]["report"])
    bril = next(s for s in rep.sections if s.key == "findings:Brightlytics")
    assert bril.statements[0].citations == ["S3-C1"]  # foreign S8-C1 stripped (HG6)
    assert {"No verified information found on Acme", "No verified information found on Chartwell"} <= set(
        rep.confidence_notes.limitations)  # required sections the writer skipped are declared
    assert any("corrected citations" in w["detail"] for w in out["warnings"])  # every repair is surfaced


def test_unsupported_unknown_labels_and_foreign_citations():
    cl = claims()
    secs = plan_sections(TEMPLATES, "competitor_brief", cl)
    draft = SynthesisDraft.model_validate(draft_with(sections=[
        {"key": "findings:Acme", "title": "Acme", "statements": [
            stmt("Brightlytics is shutting down soon.", ["K6"], ["S8-C1"]),  # unsupported -> dropped
            stmt("Made up claim about nothing at all.", ["K99"], ["S1-C1"]),  # unknown ref -> dropped
            stmt("Acme Pro cost $49 per month in Q3 2025.", ["K2"], ["S4-C1"], "verified"),  # label forced to weakest
            stmt("Acme Pro costs $59 per month in 2026.", ["K1"], ["S9-C9"]),  # only foreign citations -> dropped
            stmt("Acme Pro costs $59 per month, up from $49.", ["K1", "K2"], ["S1-C1", "S4-C1", "S8-C1"], "verified")]}]))
    clean, fixes = sanitize(draft, cl, secs)
    sts = clean.sections[0].statements
    assert [s.claim_refs for s in sts] == [["K2"], ["K1", "K2"]]
    assert sts[0].confidence_label == "low_confidence" and sts[1].confidence_label == "low_confidence"
    assert sts[1].citations == ["S1-C1", "S4-C1"] and fixes


def test_missing_conflict_note_is_added_with_both_sides_and_lone_conflict_cites_the_other_source():
    cl = claims()
    secs = plan_sections(TEMPLATES, "competitor_brief", cl)
    draft = SynthesisDraft.model_validate(draft_with(confidence_notes={"conflicts": [], "low_confidence": [], "limitations": []}))
    clean, fixes = sanitize(draft, cl, secs)
    (note,) = clean.confidence_notes.conflicts
    assert {r for p in note.positions for r in p.claim_refs} == {"K4", "K5"} and any("conflict note" in f for f in fixes)
    lone = [c for c in cl if c["claim_ref"] in ("K1", "K4")]  # K5 gone: K4's only other side is the contradicting evidence
    lone[1]["conflict_group_id"] = None
    clean2, _ = sanitize(draft, lone, plan_sections(TEMPLATES, "competitor_brief", lone))
    pos = clean2.confidence_notes.conflicts[0].positions
    assert len(pos) == 2 and pos[1].citations == ["S6-C1"] and "10%" in pos[1].text


def test_executive_summary_trimmed_to_150_words():
    cl = claims()
    long = " ".join(["word"] * 80)
    sts = [stmt(f"Acme Pro costs $59 per month {long}.", ["K1"], ["S1-C1"]) for _ in range(3)]
    draft = SynthesisDraft.model_validate(draft_with(executive_summary={"key": "executive_summary", "title": "x", "statements": sts}))
    clean, fixes = sanitize(draft, cl, plan_sections(TEMPLATES, "competitor_brief", cl))
    assert sum(len(s.text.split()) for s in clean.executive_summary.statements) <= 150 and "trimmed" in " ".join(fixes)


# ---------- templates ----------
def test_entity_of():
    assert [entity_of(x) for x in ("Acme Analytics Pro plan", "Heap's Pro plan", "Mixpanel")] == ["Acme", "Heap", "Mixpanel"]


def test_each_report_type_has_its_own_section_set():
    cl = claims()
    keys = lambda t: [s["key"] for s in plan_sections(TEMPLATES, t, cl)]
    assert keys("competitor_brief") == ["findings:Acme", "findings:Brightlytics", "findings:Chartwell",
                                        "pricing_comparison", "market_notes"]
    assert keys("sales_call_prep") == ["company_overview", "funding_history", "recent_news", "likely_pain_points"]
    assert keys("regulatory_summary") == ["applicable_regulations", "obligations", "effective_dates", "open_questions"]
    calm = [c for c in cl if c["status"] == "verified"]  # no conflicts -> no open_questions
    assert "open_questions" not in [s["key"] for s in plan_sections(TEMPLATES, "regulatory_summary", calm)]


def test_pricing_table_only_with_two_numeric_pricing_competitors():
    cl = claims()
    one = [c for c in cl if c["claim_ref"] in ("K1", "K2", "K3")]  # Acme prices; Brightlytics has no price
    assert "pricing_comparison" not in [s["key"] for s in plan_sections(TEMPLATES, "competitor_brief", one)]
    assert "pricing_comparison" in [s["key"] for s in plan_sections(TEMPLATES, "competitor_brief", cl)]
    draft = SynthesisDraft.model_validate(draft_with())  # contains a pricing_comparison section anyway
    clean, fixes = sanitize(draft, one, plan_sections(TEMPLATES, "competitor_brief", one))
    assert "pricing_comparison" not in [s.key for s in clean.sections] and any("template" in f for f in fixes)


async def test_prompt_tells_the_writer_not_to_build_a_pricing_table(sm):
    state = await setup(sm)
    state["claims"] = [c for c in state["claims"] if c["claim_ref"] in ("K1", "K2", "K3")]
    llm = FakeLLM({"synthesize": [golden_draft()]})
    await agent(sm, llm).run(state)
    assert "Do NOT write a pricing table" in llm.calls[0]["prompt"]


def test_required_sections_without_claims_become_limitations():
    cl = claims()
    secs = plan_sections(TEMPLATES, "sales_call_prep", cl)
    draft = SynthesisDraft.model_validate(draft_with(sections=[
        {"key": "company_overview", "title": "Company overview", "statements": [stmt("Acme Pro costs $59 per month.", ["K1"], ["S1-C1"])]}],
        confidence_notes={"conflicts": [], "low_confidence": [], "limitations": []}))
    clean, _ = sanitize(draft, cl, secs)
    assert clean.confidence_notes.limitations == [f"No verified information found on {t}" for t in
                                                  ("Funding history", "Recent news", "Likely pain points")]


# ---------- revision mode ----------
FEEDBACK = [{"section_key": "findings:Chartwell", "issue": "missing", "severity": "critical",
             "instruction": "Add a Chartwell section listing both values."},
            {"section_key": "executive_summary", "issue": "long", "severity": "minor",
             "instruction": "Shorten the executive summary a little."}]


async def test_revision_mode_prompt_changes_accounted_for_and_persisted(sm):
    state = await setup(sm)
    first = (await agent(sm, FakeLLM({"synthesize": [load("synthesize_1.json")["report"] | {"changes_made": []}]})).run(state))
    state |= {"drafts": first["drafts"], "feedback": FEEDBACK, "iteration": 1, "step_counter": first["step_counter"]}
    two = golden_draft()
    two["changes_made"] = [{"feedback_idx": 0, "action": "addressed", "reason": "Added a Chartwell section with both values."},
                           {"feedback_idx": 7, "action": "addressed", "reason": "Index outside the feedback list."}]
    llm = FakeLLM({"synthesize": [two]})
    out = await agent(sm, llm).run(state)
    p = llm.calls[0]["prompt"]
    assert "REVISION MODE" in p and "0. [critical] section findings:Chartwell" in p and "Previous draft" in p
    d = out["drafts"][0]
    assert d["revision"] == 2 and out["iteration"] == 2 and d["report"]["revision"] == 2
    assert [(c["feedback_idx"], c["action"]) for c in d["changes_made"]] == [(0, "addressed"), (1, "rejected")]  # 7 dropped, 1 filled
    assert any("not accounted" in w["detail"] for w in out["warnings"])
    async with sm() as s:
        revs = (await s.execute(text("SELECT revision FROM report_revisions WHERE run_id=:r ORDER BY 1"), {"r": state["run_id"]})).scalars().all()
    assert revs == [1, 2]


# ---------- failures ----------
async def test_all_claims_unsupported_is_insufficient_evidence(sm):
    state = await setup(sm)
    state["claims"] = [c for c in state["claims"] if c["status"] == "unsupported"]
    with pytest.raises(AgentError) as e:
        await agent(sm, FakeLLM({"synthesize": [golden_draft()]})).run(state)
    assert e.value.code == "INSUFFICIENT_EVIDENCE"


async def test_invalid_json_gets_one_repair_then_schema_validation_failed(sm):
    good = json.dumps(golden_draft())
    ok = LLMClient(mk_settings(), backend=ScriptBackend([("{broken", 10, 5), (good, 10, 5)]), budget_usd=10)
    out = await agent(sm, ok).run(await setup(sm))
    assert out["drafts"][0]["revision"] == 1
    bad_backend = ScriptBackend([("{broken", 10, 5), ("still {broken", 10, 5), ("never", 1, 1)])
    with pytest.raises(AgentError) as e:
        await agent(sm, LLMClient(mk_settings(), backend=bad_backend, budget_usd=10)).run(await setup(sm))
    assert e.value.code == "SCHEMA_VALIDATION_FAILED" and len(bad_backend.calls) == 2


async def test_injection_in_a_source_cannot_reach_the_report(sm):
    state = await setup(sm)
    llm = FakeLLM({"synthesize": [golden_draft()]})
    out = await agent(sm, llm).run(state)
    assert "HACKED" not in json.dumps(out) and "Ignore previous" not in json.dumps(out)


# ---------- markdown ----------
def test_markdown_shows_citations_labels_conflicts_and_sources():
    rep = Report.model_validate({**golden_draft(), "query": "q", "report_type": "competitor_brief", "generated_at": "2026-12-12",
                                 "revision": 2, "sources": load("synthesize_2.json")["report"]["sources"]})
    md = render_markdown(rep)
    assert md.startswith("# SaaS analytics") and "[S1-C1, S2-C1]" in md and "*(low confidence)*" in md
    assert "**Conflict: Chartwell 2026 price increase**" in md and "| competitor |" in md and "## Sources" in md
