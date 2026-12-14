"""Phase 11 endpoints on real stored data: the newest completed real run (the seeded real demo run at least) supplies the report,
claims, citations and events; rows made here (running / finished placeholders) carry no research content."""
import io
import json
import uuid

import pytest
from docx import Document
from sqlalchemy import text

from api.deps import hash_key
from services import trace_service as ts

from .conftest import is_envelope

pytestmark = pytest.mark.usefixtures("seeded_run")  # a real recorded run is always in the database


async def real_run(sm):
    async with sm() as s:
        rid = (await s.execute(text(
            "SELECT x.id FROM research_runs x JOIN reports p ON p.run_id = x.id WHERE x.status = 'completed' "
            "AND EXISTS (SELECT 1 FROM claims c WHERE c.run_id = x.id) AND EXISTS (SELECT 1 FROM report_citations rc "
            "WHERE rc.revision_id = p.revision_id) AND EXISTS (SELECT 1 FROM run_events e WHERE e.run_id = x.id "
            "AND e.event = 'run_finished') ORDER BY x.created_at DESC LIMIT 1"))).scalar()
    if rid is None:
        pytest.skip("no completed real run with claims, citations and events in the database")
    return rid


async def key_and_id(make_key, sm):
    key = await make_key()
    async with sm() as s:
        kid = (await s.execute(text("SELECT id FROM api_keys WHERE key_hash = :h"), {"h": hash_key(key)})).scalar_one()
    return key, kid


async def placeholder(sm, kid, status):
    async with sm() as s:
        rid = await ts.create_run(s, "placeholder run for a status test", api_key_id=kid)
        if status == "running":
            await ts.update_run_status(s, rid, "running")
        else:
            await s.execute(text("UPDATE research_runs SET status = :st, outcome = 'passed' WHERE id = :i"),
                            {"st": status, "i": rid})
            await s.commit()
    return rid


async def test_report_export_json_md_docx_keep_citations_and_sources(env):
    client, make_key, sm = env
    c, _ = await client()
    key, _kid = await key_and_id(make_key, sm)
    h, rid = {"X-API-Key": key}, await real_run(sm)
    j = (await c.get(f"/research/{rid}/report", headers=h)).json()
    assert j["run_id"] == str(rid) and j["report"]["title"] and j["report"]["sources"] and j["outcome"] in ("passed", "best_effort")
    md = await c.get(f"/research/{rid}/report", params={"format": "md"}, headers=h)
    assert md.headers["content-type"].startswith("text/markdown") and "[S" in md.text and "Sources" in md.text
    d = await c.get(f"/research/{rid}/report", params={"format": "docx"}, headers=h)
    assert d.headers["content-disposition"] == f'attachment; filename="research_{rid}.docx"'
    words = "\n".join(p.text for p in Document(io.BytesIO(d.content)).paragraphs)
    assert j["report"]["title"] in words and "Sources" in words and "[S" in words
    assert "trace" in (await c.get(f"/research/{rid}/report", params={"include_trace": True}, headers=h)).json()
    first = (await c.get(f"/research/{rid}/report", params={"revision": 1}, headers=h)).json()
    assert first["revision"] == 1
    is_envelope(await c.get(f"/research/{rid}/report", params={"format": "pdf"}, headers=h), 400, "BAD_REQUEST")
    is_envelope(await c.get(f"/research/{uuid.uuid4()}/report", headers=h), 404, "NOT_FOUND")


async def test_report_of_an_unfinished_run_is_409_and_of_a_failed_run_without_report_is_404(env):
    client, make_key, sm = env
    c, _ = await client()
    key, kid = await key_and_id(make_key, sm)
    h = {"X-API-Key": key}
    running = await placeholder(sm, kid, "running")
    is_envelope(await c.get(f"/research/{running}/report", headers=h), 409, "RUN_NOT_FINISHED")
    failed = await placeholder(sm, kid, "failed")
    is_envelope(await c.get(f"/research/{failed}/report", headers=h), 404, "NOT_FOUND")


async def test_trace_since_step_returns_only_newer_ordered_steps(env):
    client, make_key, sm = env
    c, _ = await client()
    key, _kid = await key_and_id(make_key, sm)
    h, rid = {"X-API-Key": key}, await real_run(sm)
    steps = (await c.get(f"/research/{rid}/trace", headers=h)).json()["steps"]
    idx = [s["step_index"] for s in steps]
    assert len(idx) >= 4 and idx == sorted(idx) and {"agent", "status", "tokens_in", "cost_usd", "tool_calls"} <= set(steps[0])
    later = (await c.get(f"/research/{rid}/trace", params={"since_step": idx[1]}, headers=h)).json()["steps"]
    assert [s["step_index"] for s in later] == [i for i in idx if i > idx[1]]


async def test_claims_filter_by_status_and_evidence_on_request(env):
    client, make_key, sm = env
    c, _ = await client()
    key, _kid = await key_and_id(make_key, sm)
    h, rid = {"X-API-Key": key}, await real_run(sm)
    body = (await c.get(f"/research/{rid}/claims", headers=h)).json()
    assert body["claims"] and sum(body["summary"].values()) == len(body["claims"]) and "evidence" not in body["claims"][0]
    status = body["claims"][0]["status"]
    only = (await c.get(f"/research/{rid}/claims", params={"status": status, "include_evidence": True}, headers=h)).json()
    assert only["claims"] and all(x["status"] == status for x in only["claims"]) and "evidence" in only["claims"][0]
    ev = [e for x in only["claims"] for e in x["evidence"]]
    assert ev and {"chunk_ref", "stance", "strength"} <= set(ev[0])
    is_envelope(await c.get(f"/research/{rid}/claims", params={"status": "bogus"}, headers=h), 422, "VALIDATION_ERROR")


async def test_sources_citations_and_revisions_shapes(env):
    client, make_key, sm = env
    c, _ = await client()
    key, _kid = await key_and_id(make_key, sm)
    h, rid = {"X-API-Key": key}, await real_run(sm)
    src = (await c.get(f"/research/{rid}/sources", params={"include_chunks": True}, headers=h)).json()["sources"]
    assert src and {"source_ref", "origin", "title", "domain", "reliability_score", "cited_in_final", "chunks"} <= set(src[0])
    cited = (await c.get(f"/research/{rid}/sources", params={"cited_only": True}, headers=h)).json()["sources"]
    assert cited and all(s["cited_in_final"] for s in cited) and len(cited) <= len(src)
    cit = (await c.get(f"/research/{rid}/citations", headers=h)).json()["citations"]
    assert cit and cit[0]["chunks"] and {"section_key", "statement_idx", "statement", "claim_refs", "claim_statuses"} <= set(cit[0])
    assert all(ch["chunk_ref"].startswith("S") for x in cit for ch in x["chunks"])
    rev = (await c.get(f"/research/{rid}/revisions", params={"include_content": True}, headers=h)).json()
    assert rev["revisions"] and rev["selected_revision"] in [r["revision"] for r in rev["revisions"]]
    crit = [r["critique"] for r in rev["revisions"] if r["critique"]]
    assert crit and {"overall_score", "scores", "passed", "hard_gate_failures", "feedback"} <= set(crit[0])
    assert "content" in rev["revisions"][0]


def sse(text_: str):
    out, cur = [], {}
    for line in text_.splitlines():
        if not line.strip():
            if cur:
                out.append(cur)
            cur = {}
        elif not line.startswith(":"):
            k, _, v = line.partition(":")
            cur[k] = v.strip()
    if cur:
        out.append(cur)
    return out


async def test_sse_replays_in_order_resumes_after_last_event_id_and_closes_after_run_finished(env):
    client, make_key, sm = env
    c, _ = await client()
    key, _kid = await key_and_id(make_key, sm)
    h, rid = {"X-API-Key": key}, await real_run(sm)
    r = await c.get(f"/research/{rid}/stream", headers=h)
    assert r.headers["content-type"].startswith("text/event-stream")
    evs = sse(r.text)
    ids = [int(e["id"]) for e in evs]
    assert ids == list(range(1, len(ids) + 1)) and evs[0]["event"] == "run_started" and evs[-1]["event"] == "run_finished"
    assert json.loads(evs[-1]["data"])
    mid = ids[len(ids) // 2]
    rest = sse((await c.get(f"/research/{rid}/stream", headers={**h, "Last-Event-ID": str(mid)})).text)
    assert [int(e["id"]) for e in rest] == [i for i in ids if i > mid]
    is_envelope(await c.get(f"/research/{uuid.uuid4()}/stream", headers=h), 404, "NOT_FOUND")
    is_envelope(await c.get(f"/research/{rid}/stream", params={"api_key": key}), 401, "UNAUTHORIZED")  # query key is off


async def test_cancel_running_is_202_finished_is_409_unknown_is_404(env):
    client, make_key, sm = env
    c, _ = await client()
    key, kid = await key_and_id(make_key, sm)
    h = {"X-API-Key": key}
    running = await placeholder(sm, kid, "running")
    r = await c.post(f"/research/{running}/cancel", headers=h)
    assert r.status_code == 202 and r.json()["cancel_requested"] is True
    async with sm() as s:
        assert (await s.execute(text("SELECT cancel_requested FROM research_runs WHERE id = :i"), {"i": running})).scalar()
    done = await placeholder(sm, kid, "completed")
    is_envelope(await c.post(f"/research/{done}/cancel", headers=h), 409, "RUN_ALREADY_FINISHED")
    is_envelope(await c.post(f"/research/{uuid.uuid4()}/cancel", headers=h), 404, "NOT_FOUND")


async def test_delete_running_is_409_and_delete_finished_cascades_to_204(env):
    client, make_key, sm = env
    c, _ = await client()
    key, kid = await key_and_id(make_key, sm)
    h = {"X-API-Key": key}
    running = await placeholder(sm, kid, "running")
    is_envelope(await c.delete(f"/research/{running}", headers=h), 409, "RUN_IN_PROGRESS")
    done = await placeholder(sm, kid, "completed")
    async with sm() as s:
        await ts.insert_event(s, done, "run_started", {})
    assert (await c.delete(f"/research/{done}", headers=h)).status_code == 204
    is_envelope(await c.get(f"/research/{done}", headers=h), 404, "NOT_FOUND")
    async with sm() as s:
        assert (await s.execute(text("SELECT count(*) FROM run_events WHERE run_id = :i"), {"i": done})).scalar() == 0


async def test_claim_label_is_saved_updated_and_unknown_claim_is_404(env):
    client, make_key, sm = env
    c, _ = await client()
    key, _kid = await key_and_id(make_key, sm)
    h, rid = {"X-API-Key": key}, await real_run(sm)
    async with sm() as s:
        ref = (await s.execute(text("SELECT claim_ref FROM claims WHERE run_id = :r AND NOT EXISTS (SELECT 1 FROM claim_labels l "
                                    "WHERE l.claim_id = claims.id) ORDER BY claim_ref LIMIT 1"), {"r": rid})).scalar()
    if ref is None:
        pytest.skip("every claim of the newest real run already has a label")
    try:
        r = await c.post(f"/research/{rid}/claims/{ref}/label", json={"grounded": False, "error_type": "wrong_chunk", "notes": "t"}, headers=h)
        assert r.status_code == 200 and r.json()["grounded"] is False
        r2 = await c.post(f"/research/{rid}/claims/{ref}/label", json={"grounded": True}, headers=h)
        assert r2.json()["grounded"] is True and r2.json()["error_type"] is None
        async with sm() as s:
            n = (await s.execute(text("SELECT count(*) FROM claim_labels l JOIN claims c ON c.id = l.claim_id "
                                      "WHERE c.run_id = :r AND c.claim_ref = :c AND l.grounded"), {"r": rid, "c": ref})).scalar()
        assert n == 1
    finally:
        async with sm() as s:
            await s.execute(text("DELETE FROM claim_labels WHERE claim_id IN (SELECT id FROM claims WHERE run_id = :r AND claim_ref = :c)"),
                            {"r": rid, "c": ref})
            await s.commit()
    is_envelope(await c.post(f"/research/{rid}/claims/K9999/label", json={"grounded": True}, headers=h), 404, "NOT_FOUND")
    is_envelope(await c.post(f"/research/{rid}/claims/{ref}/label", json={"grounded": True, "error_type": "x"}, headers=h),
                422, "VALIDATION_ERROR")


async def test_metrics_summary_reports_the_resume_metrics_and_filters(env):
    client, make_key, sm = env
    c, _ = await client()
    key, _kid = await key_and_id(make_key, sm)
    h = {"X-API-Key": key}
    m = (await c.get("/metrics/summary", headers=h)).json()
    assert {"runs", "avg_seconds_per_report", "p50_seconds", "avg_sources_per_report", "first_pass_rate_pct", "avg_iterations",
            "avg_cost_usd", "avg_score_lift", "window"} <= set(m) and m["runs"] >= 1
    none = (await c.get("/metrics/summary", params={"from": "2999-01-01T00:00:00Z"}, headers=h)).json()
    assert none["runs"] == 0 and none["avg_cost_usd"] is None
    one = (await c.get("/metrics/summary", params={"report_type": "regulatory_summary"}, headers=h)).json()
    assert one["runs"] <= m["runs"]
    is_envelope(await c.get("/metrics/summary", params={"report_type": "x"}, headers=h), 422, "VALIDATION_ERROR")
