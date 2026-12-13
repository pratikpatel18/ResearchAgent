"""Phase 11: report export, evidence, trace, revisions, labels, cancel, delete and the SSE stream."""
import json
import uuid
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import text
from sse_starlette.sse import EventSourceResponse

from api.deps import Caller, authenticate
from api.errors import ApiError
from api.routers.research import iso
from schemas.report_schema import Report
from services.export_service import docx_bytes
from tools.citation_checker import _statements

router = APIRouter(prefix="/research", tags=["research"])
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def num(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


async def run_status(request: Request, run_id: uuid.UUID) -> str:
    async with request.app.state.sessionmaker() as s:
        st = (await s.execute(text("SELECT status::text FROM research_runs WHERE id = :i"), {"i": run_id})).scalar()
    if st is None:
        raise ApiError(404, "NOT_FOUND", "no such run")
    return str(st)


async def trace_rows(request: Request, run_id: uuid.UUID, since: int = 0) -> list[dict[str, Any]]:
    async with request.app.state.sessionmaker() as s:
        rows = (await s.execute(text(
            "SELECT step_index, agent::text agent, iteration, status::text status, started_at, duration_ms, tokens_in, "
            "tokens_out, cost_usd, input_summary, output_summary, tool_calls FROM agent_traces "
            "WHERE run_id = :r AND step_index > :n ORDER BY step_index"), {"r": run_id, "n": since})).mappings().all()
    return [{**r, "started_at": iso(r["started_at"]), "cost_usd": num(r["cost_usd"])} for r in rows]


@router.get("/{run_id}/report")
async def report(run_id: uuid.UUID, request: Request, format: str = "json", revision: int | None = None,
                 include_trace: bool = False, _: Caller = Depends(authenticate)) -> Response:
    if format not in ("json", "md", "docx"):
        raise ApiError(400, "BAD_REQUEST", "format must be json, md or docx")
    if await run_status(request, run_id) in ("queued", "running"):
        raise ApiError(409, "RUN_NOT_FINISHED", "the run has not finished yet")
    async with request.app.state.sessionmaker() as s:
        if revision is not None:
            row = (await s.execute(text("SELECT revision, content, markdown, NULL AS outcome FROM report_revisions "
                                        "WHERE run_id = :r AND revision = :v"), {"r": run_id, "v": revision})).mappings().first()
        else:
            row = (await s.execute(text(
                "SELECT v.revision, p.content, p.markdown, p.outcome::text AS outcome FROM reports p "
                "JOIN report_revisions v ON v.id = p.revision_id WHERE p.run_id = :r"), {"r": run_id})).mappings().first()
    if row is None:
        raise ApiError(404, "NOT_FOUND", "this run has no report")
    if format == "md":
        return PlainTextResponse(row["markdown"], media_type="text/markdown")
    if format == "docx":
        return Response(docx_bytes(row["content"]), media_type=DOCX,
                        headers={"Content-Disposition": f'attachment; filename="research_{run_id}.docx"'})
    body: dict[str, Any] = {"run_id": str(run_id), "revision": row["revision"], "outcome": row["outcome"],
                            "report": row["content"]}
    if include_trace:
        body["trace"] = await trace_rows(request, run_id)
    return Response(json.dumps(body, default=str), media_type="application/json")


@router.get("/{run_id}/trace")
async def trace(run_id: uuid.UUID, request: Request, since_step: int = Query(0, ge=0),
                _: Caller = Depends(authenticate)) -> dict[str, Any]:
    await run_status(request, run_id)
    return {"run_id": str(run_id), "steps": await trace_rows(request, run_id, since_step)}


@router.get("/{run_id}/sources")
async def sources(run_id: uuid.UUID, request: Request, include_chunks: bool = False, cited_only: bool = False,
                  _: Caller = Depends(authenticate)) -> dict[str, Any]:
    await run_status(request, run_id)
    async with request.app.state.sessionmaker() as s:
        rows = (await s.execute(text(
            "SELECT s.id, s.source_ref, s.origin::text origin, s.title, s.url, s.domain, s.published_at, s.reliability_score, "
            "d.source_ref AS duplicate_of, EXISTS (SELECT 1 FROM reports p JOIN report_citations rc ON rc.revision_id = p.revision_id "
            "JOIN source_chunks c ON c.id = rc.chunk_id WHERE p.run_id = s.run_id AND c.source_id = s.id) AS cited_in_final "
            "FROM sources s LEFT JOIN sources d ON d.id = s.duplicate_of WHERE s.run_id = :r ORDER BY length(s.source_ref), s.source_ref"),
            {"r": run_id})).mappings().all()
        chunks: dict[Any, list[dict[str, Any]]] = {}
        if include_chunks:
            for c in (await s.execute(text("SELECT source_id, chunk_ref, text FROM source_chunks WHERE run_id = :r "
                                           "ORDER BY chunk_index"), {"r": run_id})).mappings().all():
                chunks.setdefault(c["source_id"], []).append({"chunk_ref": c["chunk_ref"], "text": c["text"]})
    out = []
    for r in rows:
        if cited_only and not r["cited_in_final"]:
            continue
        item = {k: num(v) for k, v in r.items() if k != "id"} | {"published_at": iso(r["published_at"])}
        if include_chunks:
            item["chunks"] = chunks.get(r["id"], [])
        out.append(item)
    return {"run_id": str(run_id), "sources": out}


@router.get("/{run_id}/claims")
async def claims(run_id: uuid.UUID, request: Request,
                 status: Literal["verified", "low_confidence", "conflicting", "unsupported"] | None = None,
                 subject: str | None = None, include_evidence: bool = False,
                 _: Caller = Depends(authenticate)) -> dict[str, Any]:
    await run_status(request, run_id)
    where = ["c.run_id = :r"]
    p: dict[str, Any] = {"r": run_id}
    if status:
        where.append("c.status::text = :st")
        p["st"] = status
    if subject:
        where.append("c.subject ILIKE :sub")
        p["sub"] = f"%{subject}%"
    async with request.app.state.sessionmaker() as s:
        counts = dict((await s.execute(text("SELECT status::text, count(*) FROM claims WHERE run_id = :r GROUP BY 1"),
                                       {"r": run_id})).all())
        rows = (await s.execute(text(
            "SELECT c.id, c.claim_ref, c.text, c.subject, c.status::text status, c.confidence, c.independent_source_count, "
            "c.conflict_group_id, c.rationale FROM claims c WHERE " + " AND ".join(where) +
            " ORDER BY length(c.claim_ref), c.claim_ref"), p)).mappings().all()
        ev: dict[Any, list[dict[str, Any]]] = {}
        if include_evidence:
            for e in (await s.execute(text(
                    "SELECT ce.claim_id, sc.chunk_ref, ce.stance::text stance, ce.strength, ce.extracted_value, ce.excerpt, s.url "
                    "FROM claim_evidence ce JOIN source_chunks sc ON sc.id = ce.chunk_id LEFT JOIN sources s ON s.id = sc.source_id "
                    "JOIN claims c ON c.id = ce.claim_id WHERE c.run_id = :r ORDER BY ce.id"), {"r": run_id})).mappings().all():
                ev.setdefault(e["claim_id"], []).append({k: num(v) for k, v in e.items() if k != "claim_id"})
    items = []
    for r in rows:
        item = {k: (str(v) if k == "conflict_group_id" and v else num(v)) for k, v in r.items() if k != "id"}
        if include_evidence:
            item["evidence"] = ev.get(r["id"], [])
        items.append(item)
    return {"run_id": str(run_id), "summary": counts, "claims": items}


@router.get("/{run_id}/citations")
async def citations(run_id: uuid.UUID, request: Request, _: Caller = Depends(authenticate)) -> dict[str, Any]:
    await run_status(request, run_id)
    async with request.app.state.sessionmaker() as s:
        rep = (await s.execute(text("SELECT revision_id, content FROM reports WHERE run_id = :r"), {"r": run_id})).mappings().first()
        if rep is None:
            raise ApiError(404, "NOT_FOUND", "this run has no report")
        rows = (await s.execute(text(
            "SELECT rc.section_key, rc.statement_idx, c.claim_ref, c.status::text cstatus, sc.chunk_ref, s.title, s.url, "
            "sc.text, s.origin::text origin FROM report_citations rc JOIN source_chunks sc ON sc.id = rc.chunk_id "
            "LEFT JOIN sources s ON s.id = sc.source_id LEFT JOIN claims c ON c.id = rc.claim_id "
            "WHERE rc.revision_id = :v ORDER BY rc.section_key, rc.statement_idx"), {"v": rep["revision_id"]})).mappings().all()
    texts = {(k, i): st.text for k, i, st in _statements(Report.model_validate(rep["content"]))}
    grouped: dict[tuple[str, int], dict[str, Any]] = {}
    for r in rows:
        g = grouped.setdefault((r["section_key"], r["statement_idx"]), {
            "section_key": r["section_key"], "statement_idx": r["statement_idx"],
            "statement": texts.get((r["section_key"], r["statement_idx"])), "claim_refs": [], "claim_statuses": [], "chunks": []})
        if r["claim_ref"] and r["claim_ref"] not in g["claim_refs"]:
            g["claim_refs"].append(r["claim_ref"])
            g["claim_statuses"].append(r["cstatus"])
        if r["chunk_ref"] not in [c["chunk_ref"] for c in g["chunks"]]:
            g["chunks"].append({"chunk_ref": r["chunk_ref"], "source_title": r["title"], "url": r["url"],
                                "excerpt": (r["text"] or "")[:300], "origin": r["origin"]})
    return {"run_id": str(run_id), "citations": list(grouped.values())}


@router.get("/{run_id}/revisions")
async def revisions(run_id: uuid.UUID, request: Request, include_content: bool = False,
                    _: Caller = Depends(authenticate)) -> dict[str, Any]:
    await run_status(request, run_id)
    async with request.app.state.sessionmaker() as s:
        rows = (await s.execute(text(
            "SELECT v.revision, v.created_at, v.changes_made, v.content, c.overall_score, c.score_factual_grounding g, "
            "c.score_completeness cp, c.score_source_coverage sc, c.score_confidence_calibration cc, c.score_clarity cl, "
            "c.passed, c.hard_gate_failures, c.feedback FROM report_revisions v LEFT JOIN critiques c ON c.revision_id = v.id "
            "WHERE v.run_id = :r ORDER BY v.revision"), {"r": run_id})).mappings().all()
        sel = (await s.execute(text("SELECT v.revision FROM reports p JOIN report_revisions v ON v.id = p.revision_id "
                                    "WHERE p.run_id = :r"), {"r": run_id})).scalar()
    out = []
    for r in rows:
        item: dict[str, Any] = {"revision": r["revision"], "created_at": iso(r["created_at"]), "changes_made": r["changes_made"],
                                "critique": None if r["overall_score"] is None else {
                                    "overall_score": num(r["overall_score"]), "passed": r["passed"],
                                    "scores": {"factual_grounding": num(r["g"]), "completeness": num(r["cp"]),
                                               "source_coverage": num(r["sc"]), "confidence_calibration": num(r["cc"]),
                                               "clarity": num(r["cl"])},
                                    "hard_gate_failures": r["hard_gate_failures"], "feedback": r["feedback"]}}
        if include_content:
            item["content"] = r["content"]
        out.append(item)
    return {"run_id": str(run_id), "selected_revision": sel, "revisions": out}


class Label(BaseModel):
    grounded: bool
    error_type: Literal["false_verified", "false_conflict", "wrong_chunk", "other"] | None = None
    notes: str | None = None


@router.post("/{run_id}/claims/{claim_ref}/label")
async def label(run_id: uuid.UUID, claim_ref: str, body: Label, request: Request,
                _: Caller = Depends(authenticate)) -> dict[str, Any]:
    async with request.app.state.sessionmaker() as s:
        cid = (await s.execute(text("SELECT id FROM claims WHERE run_id = :r AND claim_ref = :c"),
                               {"r": run_id, "c": claim_ref})).scalar()
        if cid is None:
            raise ApiError(404, "NOT_FOUND", "no such claim")
        row = (await s.execute(text(
            "INSERT INTO claim_labels (claim_id, grounded, error_type, notes) VALUES (:i, :g, :e, :n) "
            "ON CONFLICT (claim_id) DO UPDATE SET grounded = :g, error_type = :e, notes = :n, labeled_at = now() "
            "RETURNING labeled_at"), {"i": cid, "g": body.grounded, "e": body.error_type, "n": body.notes})).scalar_one()
        await s.commit()
    return {"run_id": str(run_id), "claim_ref": claim_ref, **body.model_dump(), "labeled_at": iso(row)}


@router.post("/{run_id}/cancel", status_code=202)
async def cancel(run_id: uuid.UUID, request: Request, _: Caller = Depends(authenticate)) -> dict[str, Any]:
    st = await run_status(request, run_id)
    if not await request.app.state.service.cancel(run_id):
        raise ApiError(409, "RUN_ALREADY_FINISHED", f"the run is already {st}")
    return {"run_id": str(run_id), "status": await run_status(request, run_id), "cancel_requested": True}


@router.delete("/{run_id}", status_code=204)
async def delete(run_id: uuid.UUID, request: Request, _: Caller = Depends(authenticate)) -> Response:
    if await run_status(request, run_id) in ("queued", "running"):
        raise ApiError(409, "RUN_IN_PROGRESS", "cancel the run before deleting it")
    async with request.app.state.sessionmaker() as s:
        await s.execute(text("DELETE FROM research_runs WHERE id = :i"), {"i": run_id})
        await s.commit()
    return Response(status_code=204)


@router.get("/{run_id}/stream")
async def stream(run_id: uuid.UUID, request: Request, _: Caller = Depends(authenticate)) -> EventSourceResponse:
    await run_status(request, run_id)
    try:
        after = int(request.headers.get("last-event-id") or 0)
    except ValueError:
        after = 0

    async def events() -> Any:
        async for seq, event, data in request.app.state.service.bus.subscribe(run_id, after):
            yield {"id": str(seq), "event": event, "data": json.dumps(data, default=str)}

    return EventSourceResponse(events(), ping=15)  # ": ping" comment every 15 s; ends after run_finished
