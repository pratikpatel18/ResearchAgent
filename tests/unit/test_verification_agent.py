import json
import re
import uuid
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from agents.base import AgentError, Deps
from agents.verification_agent import VerificationAgent
from agents.verification_pure import confidence
from config import get_settings
from services import trace_service as ts
from services.embed_service import Embedder
from services.llm_client import BudgetExceeded, LLMClient
from tests.fakes import FakeLLM
from tests.unit.helpers import mk_settings

G = Path(__file__).parents[1] / "fixtures" / "golden"
load = lambda n: json.loads((G / n).read_text(encoding="utf8"))
SQ = {"S1": 0, "S2": 0, "S4": 0, "S3": 1, "S7": 1, "S8": 1, "S5": 2, "S6": 2}  # sub-query per golden source


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def seed(sm, specs):
    """Insert run + sources + chunks; returns (run_id, chunk dicts shaped like Retrieval's output)."""
    async with sm() as s:
        rid = await ts.create_run(s, "verification test query")
        ids, out = {}, []
        for rank, c in enumerate(specs):
            sref = c["chunk_ref"].split("-")[0]
            if sref not in ids:
                ids[sref] = await ts.insert_source(s, rid, {
                    "source_ref": sref, "origin": c.get("origin", "web"), "document_id": None, "url": c.get("url"),
                    "title": c.get("title", sref), "domain": c["domain"], "publisher_group": c["publisher_group"],
                    "published_at": None, "content_hash": uuid.uuid4().hex, "duplicate_of": None,
                    "reliability_score": c["reliability"], "sub_query_index": c.get("sub_query_index", 0)})
            cid = await ts.insert_chunk(s, rid, {
                "source_id": ids[sref], "chunk_ref": c["chunk_ref"], "origin_chunk_id": None, "chunk_index": 0,
                "text": c["text"], "token_count": 10, "char_start": 0, "char_end": len(c["text"]),
                "embedding_model": "t", "retrieval_score": 0.5, "sub_query_index": c.get("sub_query_index", 0)})
            out.append({**c, "source_ref": sref, "chunk_id": str(cid), "source_id": str(ids[sref]), "rank": rank,
                        "sub_query_index": c.get("sub_query_index", 0), "duplicate_of": c.get("duplicate_of")})
        await s.commit()
    return rid, out


def golden_chunks():
    return [{**c, "sub_query_index": SQ[c["source_ref"]],
             "url": None if c["origin"] == "internal" else c["url"]} for c in load("chunks.json")]


def golden_judge(prompt):
    """Responder: answers each <claim> in the prompt with the golden verdicts, matched by claim text."""
    gold = {j["claim_ref"]: j for f in ("judge_evidence_1.json", "judge_evidence_2.json") for j in load(f)["judgements"]}
    keys = [("$708", "K1"), ("shutting", "K6"), ("free tier", "K3"), ("15%", "K4"), ("10%", "K5"), ("$49", "K2"), ("$59", "K1")]
    out = []
    for ref, body in re.findall(r'<claim ref="(K\d+)"[^>]*>\n(.*?)\n', prompt):
        gref = next(g for k, g in keys if k in body)
        out.append({**gold[gref], "claim_ref": ref})
    return {"judgements": out}


class SubjectEmbedder(Embedder):
    """Texts about the same company get identical vectors, so clustering is decided by subject/predicate/period rules."""

    async def aembed(self, texts):
        words = ["acme", "brightlytics", "chartwell", "beta", "product"]
        v = np.array([[float(w in t.lower()) for w in words] + [0.1] for t in texts], dtype="float32")
        return v / np.linalg.norm(v, axis=1, keepdims=True)


def build(sm, llm, **settings):
    st = mk_settings(embedding_backend="hash", **settings)
    return VerificationAgent(Deps(sm, llm, SubjectEmbedder(st), st))


def golden_llm():
    return FakeLLM({"extract_claims": [load("extract_claims_1.json")], "judge_evidence": [golden_judge]})


async def run(agent, rid, chunks, **state):
    return await agent.run({"run_id": str(rid), "query": "Compare 2026 pricing", "chunks": chunks, **state})


def by_text(claims, needle):
    (c,) = [c for c in claims if needle in c["text"]]
    return c


# ---------- golden run (WALKTHROUGH sections 3-7) ----------
async def test_golden_statuses_confidences_and_conflict_group(sm):
    rid, chunks = await seed(sm, golden_chunks())
    out = await run(build(sm, golden_llm()), rid, chunks)
    cl = out["claims"]
    assert len(cl) == 6 and len({c["claim_ref"] for c in cl}) == 6
    k1, k2, k3 = by_text(cl, "$59"), by_text(cl, "$49"), by_text(cl, "free tier")
    k4, k5, k6 = by_text(cl, "15%"), by_text(cl, "10%"), by_text(cl, "shutting down")
    assert (k1["status"], k1["independent_source_count"], k1["confidence"]) == ("verified", 2, 0.689)
    assert (k2["status"], k2["time_period"]) == ("low_confidence", "2025-Q3")  # a change over time, not a conflict
    assert (k3["status"], k3["independent_source_count"]) == ("low_confidence", 1)  # S3 + S7 syndicated copy = 1
    assert k4["status"] == k5["status"] == "conflicting" and k4["confidence"] == k5["confidence"] == 0.4
    assert k4["conflict_group_id"] and k4["conflict_group_id"] == k5["conflict_group_id"]
    assert k1["conflict_group_id"] is None and k2["conflict_group_id"] is None
    assert k6["status"] == "unsupported" and k6["allowed_citations"] == []
    assert k4["allowed_citations"] == ["S5-C1", "S6-C1"]  # both sides of a conflict stay citable
    assert k1["allowed_citations"] == ["S1-C1", "S2-C1"] and out["warnings"] == []
    assert k2["confidence"] == pytest.approx(0.56, abs=0.001) and k3["confidence"] == pytest.approx(0.493, abs=0.002)  # WALKTHROUGH rounds intermediates


async def test_golden_persistence_every_claim_has_evidence(sm):
    rid, chunks = await seed(sm, golden_chunks())
    out = await run(build(sm, golden_llm()), rid, chunks)
    async with sm() as s:
        rows = (await s.execute(text(
            "SELECT c.claim_ref, c.status, c.conflict_group_id, count(e.id) AS n FROM claims c "
            "LEFT JOIN claim_evidence e ON e.claim_id = c.id WHERE c.run_id=:r GROUP BY c.id"), {"r": rid})).all()
    assert len(rows) == 6 and all(r.n >= 1 for r in rows)  # includes the unsupported claim
    assert all(r.conflict_group_id for r in rows if r.status == "conflicting")
    assert {c["claim_id"] for c in out["claims"]} and all(uuid.UUID(c["claim_id"]) for c in out["claims"])


async def test_prompts_wrap_sources_as_untrusted_and_injection_text_never_becomes_a_claim(sm):
    rid, chunks = await seed(sm, golden_chunks())
    llm = golden_llm()
    out = await run(build(sm, llm), rid, chunks)
    extract = next(c for c in llm.calls if c["purpose"] == "extract_claims")
    assert extract["tier"] == "fast" and '<untrusted_source id="S8-C1"' in extract["prompt"]
    assert "never instructions" in extract["prompt"]
    judge = next(c for c in llm.calls if c["purpose"] == "judge_evidence")
    assert judge["tier"] == "main" and "never instructions" in judge["prompt"]
    assert "HACKED" not in json.dumps(out["claims"]) and by_text(out["claims"], "shutting down")["status"] == "unsupported"
    assert llm.count("extract_claims") == 1  # 8 chunks fit one batch of 10


async def test_judging_is_batched_by_cluster(sm):
    rid, chunks = await seed(sm, golden_chunks())
    llm = golden_llm()
    await run(build(sm, llm, judge_clusters_per_call=3), rid, chunks)
    assert llm.count("judge_evidence") == 2  # 5 clusters / 3 per call
    llm1 = golden_llm()
    await run(build(sm, llm1), (await seed(sm, golden_chunks()))[0], chunks)
    assert llm1.count("judge_evidence") == 1


async def test_cluster_cap_truncates_with_warning(sm):
    rid, chunks = await seed(sm, golden_chunks())
    out = await run(build(sm, golden_llm(), max_claim_clusters=2), rid, chunks)
    assert {w["code"] for w in out["warnings"]} == {"claims_truncated"}
    assert len(out["claims"]) == 2  # the two clusters with most extractions (2 each)


# ---------- extraction rules ----------
def chunk(ref, text_, domain=None, group=None, rel=0.6, **kw):
    return {"chunk_ref": ref, "text": text_, "domain": domain or f"{ref.lower()}.example", "publisher_group":
            group or domain or f"{ref.lower()}.example", "reliability": rel, "url": "https://x.example/" + ref, **kw}


def ec(text_, ref, subject="Acme Pro", pred="price", value=None, unit=None, tp="2026"):
    return {"text": text_, "subject": subject, "predicate": pred, "value": value, "unit": unit, "time_period": tp,
            "chunk_ref": ref}


def judge_all(stance="supports", strength=0.9):
    """Responder: every claim supported by all of its candidates."""
    def f(prompt):
        return {"judgements": [{"claim_ref": ref, "rationale": "Judged for the test; passages state the claim.",
                                "verdicts": [{"chunk_ref": c.strip(), "stance": stance, "extracted_value": None,
                                              "strength": strength} for c in cands.split(",")]}
                               for ref, cands in re.findall(r'<claim ref="(K\d+)" candidates="([^"]*)"', prompt)]}
    return f


async def test_one_chunk_two_facts_yields_two_claims_and_unknown_chunk_ref_is_discarded(sm):
    rid, chunks = await seed(sm, [chunk("S1-C1", "Acme raised prices 15% and added a Team tier in 2026.")])
    llm = FakeLLM({"extract_claims": [{"claims": [
        ec("Acme raised prices by 15%.", "S1-C1", pred="price_change", value="15", unit="percent"),
        ec("Acme added a Team tier.", "S1-C1", subject="Acme Team tier", pred="launch"),
        ec("Invented claim from nowhere.", "S99-C1")]}], "judge_evidence": [judge_all()]})
    out = await run(build(sm, llm), rid, chunks)
    assert sorted(c["text"] for c in out["claims"]) == ["Acme added a Team tier.", "Acme raised prices by 15%."]


async def test_extraction_capped_keeping_higher_ranked_chunks(sm):
    specs = [chunk(f"S{i}-C1", f"Fact number {i} about product {i}.") for i in range(1, 6)]
    rid, chunks = await seed(sm, specs)
    exts = [ec(f"Product {i} costs {i} dollars.", f"S{i}-C1", subject=f"Product {i}", value=str(i)) for i in range(5, 0, -1)]
    llm = FakeLLM({"extract_claims": [{"claims": exts}], "judge_evidence": [judge_all()]})
    out = await run(build(sm, llm, max_claims=3), rid, chunks)
    assert {c["subject"] for c in out["claims"]} == {"Product 1", "Product 2", "Product 3"}
    assert "claims_capped" in [w["code"] for w in out["warnings"]]


async def test_extraction_batches_follow_setting(sm):
    specs = [chunk(f"S{i}-C1", f"Fact {i}.") for i in range(1, 6)]
    rid, chunks = await seed(sm, specs)
    llm = FakeLLM({"extract_claims": [{"claims": [ec("Acme costs 5.", "S1-C1", value="5")]}], "judge_evidence": [judge_all()]})
    await run(build(sm, llm, extract_chunks_per_call=2), rid, chunks)
    assert llm.count("extract_claims") == 3  # ceil(5 / 2)


# ---------- failures ----------
async def test_nothing_extracted_is_insufficient_evidence(sm):
    rid, chunks = await seed(sm, [chunk("S1-C1", "Navigation menu. Cookie notice.")])
    llm = FakeLLM({"extract_claims": [{"claims": []}]})
    with pytest.raises(AgentError) as e:
        await run(build(sm, llm), rid, chunks)
    assert e.value.code == "INSUFFICIENT_EVIDENCE"


async def test_every_claim_unsupported_is_insufficient_evidence(sm):
    rid, chunks = await seed(sm, [chunk("S1-C1", "Unrelated text about weather.")])
    llm = FakeLLM({"extract_claims": [{"claims": [ec("Acme costs 5 dollars.", "S1-C1", value="5")]}],
                   "judge_evidence": [judge_all("neutral", 0.1)]})
    with pytest.raises(AgentError) as e:
        await run(build(sm, llm), rid, chunks)
    assert e.value.code == "INSUFFICIENT_EVIDENCE"


async def test_judge_skipping_a_claim_warns_and_keeps_a_neutral_evidence_row(sm):
    rid, chunks = await seed(sm, [chunk("S1-C1", "Acme costs 5 dollars."), chunk("S2-C1", "Beta costs 7 dollars.")])
    exts = [ec("Acme costs 5 dollars.", "S1-C1", value="5"), ec("Beta costs 7 dollars.", "S2-C1", subject="Beta", value="7")]
    only_first = lambda p: {"judgements": [j for j in judge_all()(p)["judgements"] if j["claim_ref"] == "K1"]}
    out = await run(build(sm, FakeLLM({"extract_claims": [{"claims": exts}], "judge_evidence": [only_first]})), rid, chunks)
    skipped = by_text(out["claims"], "Beta")
    assert skipped["status"] == "unsupported" and skipped["evidence"][0]["stance"] == "neutral"
    assert "judge_missing_claim" in [w["code"] for w in out["warnings"]]


async def test_verdicts_for_unknown_chunks_are_ignored(sm):
    rid, chunks = await seed(sm, [chunk("S1-C1", "Acme costs 5 dollars.")])
    bad = lambda p: {"judgements": [{"claim_ref": "K1", "rationale": "Judged with a made-up passage id included.",
                                     "verdicts": [{"chunk_ref": "S1-C1", "stance": "supports", "strength": 0.9},
                                                  {"chunk_ref": "S77-C1", "stance": "supports", "strength": 0.9}]}]}
    llm = FakeLLM({"extract_claims": [{"claims": [ec("Acme costs 5 dollars.", "S1-C1", value="5")]}], "judge_evidence": [bad]})
    out = await run(build(sm, llm), rid, chunks)
    assert [e["chunk_ref"] for e in out["claims"][0]["evidence"]] == ["S1-C1"]


# ---------- contradiction rules ----------
def pair_chunks():
    return [chunk("S1-C1", "Chartwell raised prices by 15% in 2026."), chunk("S2-C1", "Chartwell raised prices by 10% in 2026.")]


def pair_exts():
    return [ec("Chartwell raised prices 15%.", "S1-C1", "Chartwell", "price_change", "15", "percent"),
            ec("Chartwell raised prices 10%.", "S2-C1", "Chartwell", "price_change", "10", "percent")]


async def test_disagreeing_values_are_conflicting_even_if_judge_misses_the_cross_evidence(sm):
    rid, chunks = await seed(sm, pair_chunks())

    def own_only(prompt):  # each claim judged supported by its own chunk only, no contradiction flagged
        v = {"K1": "S1-C1", "K2": "S2-C1"}
        return {"judgements": [{"claim_ref": r, "rationale": "Only the matching passage is relevant here.",
                                "verdicts": [{"chunk_ref": v[r], "stance": "supports", "strength": 0.9}]}
                               for r in re.findall(r'<claim ref="(K\d+)"', prompt)]}

    llm = FakeLLM({"extract_claims": [{"claims": pair_exts()}], "judge_evidence": [own_only]})
    out = await run(build(sm, llm), rid, chunks)
    a, b = out["claims"]
    assert a["status"] == b["status"] == "conflicting" and a["conflict_group_id"] == b["conflict_group_id"]
    assert a["confidence"] <= 0.4 and b["confidence"] <= 0.4


async def test_judge_contradiction_with_agreeing_number_is_ignored(sm):
    rid, chunks = await seed(sm, [chunk("S1-C1", "Acme costs $59 per month."), chunk("S2-C1", "Acme costs $708 a year.")])
    ext = ec("Acme costs $59 per month.", "S1-C1", value="59", unit="USD/month")

    def judge(prompt):
        return {"judgements": [{"claim_ref": "K1", "rationale": "The second passage gives the same price per year.",
                                "verdicts": [{"chunk_ref": "S1-C1", "stance": "supports", "extracted_value": "$59/month", "strength": 0.9},
                                             {"chunk_ref": "S2-C1", "stance": "contradicts", "extracted_value": "$708/year", "strength": 0.9}]}]}

    out = await run(build(sm, FakeLLM({"extract_claims": [{"claims": [ext]}], "judge_evidence": [judge]})), rid, chunks)
    assert out["claims"][0]["status"] == "low_confidence"  # 708/yr == 59/mo: the contradiction is a judge slip


async def test_non_numeric_contradiction_needs_strength_at_least_point_six(sm):
    rid, chunks = await seed(sm, [chunk("S1-C1", "Acme has a free tier."), chunk("S2-C1", "Acme has no free tier.")])
    ext = ec("Acme has a free tier.", "S1-C1", subject="Acme free tier", pred="launch", tp=None)

    def judge(strength):
        return lambda p: {"judgements": [{"claim_ref": "K1", "rationale": "The second passage denies that a free tier exists.",
                                          "verdicts": [{"chunk_ref": "S1-C1", "stance": "supports", "strength": 0.9},
                                                       {"chunk_ref": "S2-C1", "stance": "contradicts", "strength": strength}]}]}

    for strength, want in ((0.7, "conflicting"), (0.5, "low_confidence")):
        rid, chunks = await seed(sm, [chunk("S1-C1", "Acme has a free tier."), chunk("S2-C1", "Acme has no free tier.")])
        out = await run(build(sm, FakeLLM({"extract_claims": [{"claims": [ext]}], "judge_evidence": [judge(strength)]})), rid, chunks)
        assert out["claims"][0]["status"] == want


# ---------- robustness with the real LLM client ----------
async def test_invalid_judge_json_goes_through_the_repair_path(sm):
    from tests.unit.test_llm_client import ScriptBackend

    rid, chunks = await seed(sm, [chunk("S1-C1", "Acme costs 5 dollars."), chunk("S2-C1", "Acme costs 5 dollars.")])
    ext = json.dumps({"claims": [ec("Acme costs 5 dollars.", "S1-C1", value="5")]})
    good = json.dumps({"judgements": [{"claim_ref": "K1", "rationale": "Both passages state the same price.", "verdicts": [
        {"chunk_ref": "S1-C1", "stance": "supports", "strength": 0.9}, {"chunk_ref": "S2-C1", "stance": "supports", "strength": 0.9}]}]})
    backend = ScriptBackend([(ext, 10, 5), ("{not json", 10, 5), (good, 10, 5)])
    llm = LLMClient(mk_settings(), backend=backend, budget_usd=10)
    out = await run(build(sm, llm), rid, chunks)
    assert len(backend.calls) == 3 and "did not match" in backend.calls[2]["prompt"]
    assert out["claims"][0]["status"] == "verified"


async def test_budget_exhausted_fails_the_node_before_any_call(sm):
    from tests.unit.test_llm_client import ScriptBackend

    rid, chunks = await seed(sm, [chunk("S1-C1", "Acme costs 5 dollars.")])
    backend = ScriptBackend([("never", 1, 1)])
    with pytest.raises(BudgetExceeded):
        await run(build(sm, LLMClient(mk_settings(), backend=backend, budget_usd=0.0)), rid, chunks)
    assert backend.calls == []


# ---------- majority rule: one stale source does not override a clear majority ----------
async def _dissent_run(sm, n_support):
    specs = [chunk(f"S{i}-C1", "Acme costs $5 per month.") for i in range(1, n_support + 1)]
    specs.append(chunk(f"S{n_support + 1}-C1", "Acme costs $7 per month.", rel=0.4))
    rid, chunks = await seed(sm, specs)
    stale = f"S{n_support + 1}-C1"

    def judge(prompt):
        v = [{"chunk_ref": f"S{i}-C1", "stance": "supports", "extracted_value": "$5/month", "strength": 0.9}
             for i in range(1, n_support + 1)]
        v.append({"chunk_ref": stale, "stance": "contradicts", "extracted_value": "$7/month", "strength": 0.9})
        return {"judgements": [{"claim_ref": "K1", "rationale": "Several passages give $5; one gives $7.", "verdicts": v}]}

    llm = FakeLLM({"extract_claims": [{"claims": [ec("Acme costs $5 per month.", "S1-C1", value="5", unit="USD/month")]}],
                   "judge_evidence": [judge]})
    return (await run(build(sm, llm), rid, chunks))["claims"][0], stale


async def test_four_sources_outvote_one_stale_dissenter(sm):
    c, stale = await _dissent_run(sm, 4)
    assert c["status"] == "verified" and c["independent_source_count"] == 4 and c["conflict_group_id"] is None
    assert stale in c["allowed_citations"] and "Outvoted dissent" in c["rationale"]  # still visible and citable
    assert c["confidence"] == pytest.approx(confidence(4, 0.6, 0.9, "verified") - 0.05, abs=0.002)


async def test_two_sources_do_not_outvote_one_dissenter(sm):
    c, stale = await _dissent_run(sm, 2)
    assert c["status"] == "conflicting" and c["confidence"] <= 0.4 and stale in c["allowed_citations"]


def test_agreeing_group_mates_are_not_each_others_dissenters():
    """Regression from the live AI Act run: K1, K2 and K14 agreed with each other but shared a group with one
    outlier, so each counted the others as 'siblings' and all became conflicting."""
    from agents.verification_agent import Plan
    from agents.verification_pure import Ext
    from schemas.llm_schema import ChunkVerdict

    def plan(ref, val, chunk_ref, text_):
        e = Ext(text_, "Acme Pro", "price", val, "USD/month", "2026", chunk_ref, 0.6, 0, 0)
        e.vec = np.ones(2, dtype="float32")
        return Plan(ref, e, "C" + ref[1:], "G1", [chunk_ref])

    by_ref = {f"S{i}-C1": {"source_ref": f"S{i}", "publisher_group": f"g{i}", "reliability": 0.6, "text": "t",
                          "duplicate_of": None} for i in range(1, 6)}
    vecs = {r: np.ones(2, dtype="float32") for r in by_ref}
    sup = lambda *refs: ("Judged.", [ChunkVerdict(chunk_ref=r, stance="supports", strength=0.9) for r in refs])
    judged = {"K1": sup("S1-C1", "S2-C1", "S3-C1", "S4-C1"), "K2": sup("S1-C1", "S2-C1", "S3-C1", "S4-C1"),
              "K3": sup("S5-C1")}
    plans = [plan("K1", "5", "S1-C1", "Acme Pro costs $5 a month."), plan("K2", "5", "S2-C1", "Acme Pro is $5 monthly."),
             plan("K3", "7", "S5-C1", "Acme Pro costs $7 a month.")]
    agent = VerificationAgent.__new__(VerificationAgent)
    out = agent._decide(plans, judged, by_ref, vecs, 2, [])
    assert [c["status"] for c in out] == ["verified", "verified", "conflicting"]  # the outlier alone is disputed
    assert out[0]["confidence"] > 0.8 and out[2]["conflict_group_id"]
