"""POST /research, GET /research, GET /research/{id}."""
import asyncio
import hashlib
import json
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text

from api.deps import Caller, authenticate, rate_limited
from api.errors import ApiError
from schemas.api_schema import ResearchRequest
from services.run_service import TooManyRuns

router = APIRouter(prefix="/research", tags=["research"])
SORTS = {"created_at": "created_at", "duration_ms": "duration_ms", "final_score": "final_score"}
WAIT_SECONDS = 15


def iso(v: Any) -> str | None:
    return v.isoformat().replace("+00:00", "Z") if v is not None else None


def links(rid: Any) -> dict[str, str]:
    return {"self": f"/research/{rid}", "stream": f"/research/{rid}/stream", "trace": f"/research/{rid}/trace",
            "report": f"/research/{rid}/report"}


def summary(r: Any) -> dict[str, Any]:
    return {"run_id": str(r["id"]), "query": r["query"], "report_type": r["report_type"], "status": r["status"],
            "outcome": r["outcome"], "final_score": float(r["final_score"]) if r["final_score"] is not None else None,
            "iterations_used": r["iterations_used"], "duration_ms": r["duration_ms"],
            "total_cost_usd": float(r["total_cost_usd"]), "created_at": iso(r["created_at"]),
            "completed_at": iso(r["completed_at"])}


RUN_COLS = ("id, query, report_type::text AS report_type, status::text AS status, outcome::text AS outcome, final_score, "
            "iterations_used, duration_ms, total_cost_usd, created_at, completed_at")


@router.post("", status_code=202)
async def start(req: ResearchRequest, request: Request, wait: bool = False,
                caller: Caller = Depends(rate_limited)) -> Any:
    sm, svc = request.app.state.sessionmaker, request.app.state.service
    body_hash = hashlib.sha256(json.dumps(req.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    idem = request.headers.get("idempotency-key")
    if idem:
        async with sm() as s:
            prior = (await s.execute(text(
                f"SELECT {RUN_COLS}, request_hash FROM research_runs WHERE api_key_id = :k AND idempotency_key = :i "
                "AND created_at > now() - interval '24 hours'"), {"k": caller.key_id, "i": idem})).mappings().first()
        if prior:
            if prior["request_hash"] != body_hash:
                raise ApiError(409, "IDEMPOTENCY_CONFLICT", "this Idempotency-Key was used with a different request body")
            return {**summary(prior), "links": links(prior["id"])}
    try:
        rid = await svc.submit(req.query, req.report_type, req.options, api_key_id=caller.key_id,
                               idempotency_key=idem, request_hash=body_hash, metadata=req.metadata)
    except TooManyRuns as e:
        raise ApiError(429, "TOO_MANY_RUNS", str(e), headers={"Retry-After": "30"}) from e
    if wait:
        try:
            await asyncio.wait_for(svc.wait(rid), WAIT_SECONDS)
        except TimeoutError:
            pass  # still running: the caller gets the current state and polls
    async with sm() as s:
        r = (await s.execute(text(f"SELECT {RUN_COLS} FROM research_runs WHERE id = :i"), {"i": rid})).mappings().one()
    return {**summary(r), "links": links(rid)}


@router.get("")
async def list_runs(request: Request,
                    status: Literal["queued", "running", "completed", "failed", "cancelled"] | None = None,
                    outcome: Literal["passed", "best_effort", "cancelled", "failed"] | None = None,
                    report_type: Literal["competitor_brief", "sales_call_prep", "regulatory_summary"] | None = None, q: str | None = None, created_after: str | None = None,
                    created_before: str | None = None, sort: str = "-created_at", limit: int = Query(20, ge=1, le=100),
                    offset: int = Query(0, ge=0), _: Caller = Depends(authenticate)) -> Any:
    col = SORTS.get(sort.lstrip("-"))
    if col is None:
        raise ApiError(422, "VALIDATION_ERROR", "unknown sort field", [{"field": "sort", "issue": "unknown_field"}])
    where: list[str] = ["TRUE"]
    p: dict[str, Any] = {"limit": limit, "offset": offset}
    for name, val, expr in (("status", status, "status::text = :status"), ("outcome", outcome, "outcome::text = :outcome"),
                            ("report_type", report_type, "report_type::text = :report_type")):
        if val:
            where.append(expr)
            p[name] = val
    if q:
        where.append("query ILIKE :q")
        p["q"] = f"%{q}%"
    for name, stamp, op in (("created_after", created_after, ">="), ("created_before", created_before, "<=")):
        if stamp:
            where.append(f"created_at {op} CAST(:{name} AS timestamptz)")
            p[name] = stamp
    order = f"{col} {'DESC' if sort.startswith('-') else 'ASC'} NULLS LAST, id"
    try:
        async with request.app.state.sessionmaker() as s:
            total = (await s.execute(text(f"SELECT count(*) FROM research_runs WHERE {' AND '.join(where)}"), p)).scalar_one()
            rows = (await s.execute(text(f"SELECT {RUN_COLS} FROM research_runs WHERE {' AND '.join(where)} "
                                         f"ORDER BY {order} LIMIT :limit OFFSET :offset"), p)).mappings().all()
    except Exception as e:  # a malformed enum or timestamp filter
        if "invalid input" in str(e).lower():
            raise ApiError(422, "VALIDATION_ERROR", "invalid filter value") from e
        raise
    return {"total": total, "limit": limit, "offset": offset, "items": [summary(r) for r in rows]}


@router.get("/{run_id}")
async def get_run(run_id: uuid.UUID, request: Request, _: Caller = Depends(authenticate)) -> Any:
    async with request.app.state.sessionmaker() as s:
        r = (await s.execute(text("SELECT *, report_type::text AS rt, status::text AS st, outcome::text AS oc "
                                  "FROM research_runs WHERE id = :i"), {"i": run_id})).mappings().first()
        if r is None:
            raise ApiError(404, "NOT_FOUND", "no such run")
        out: dict[str, Any] = {"run_id": str(r["id"]), "query": r["query"], "report_type": r["rt"], "status": r["st"],
                               "outcome": r["oc"], "created_at": iso(r["created_at"]), "links": links(r["id"]),
                               "warnings": r["warnings"]}
        if r["st"] in ("queued", "running"):
            steps = (await s.execute(text("SELECT agent::text a, iteration, status::text s FROM agent_traces "
                                          "WHERE run_id = :i ORDER BY step_index"), {"i": run_id})).mappings().all()
            cur = steps[-1] if steps else None
            out["progress"] = {"current_agent": cur["a"] if cur and cur["s"] == "running" else None,
                               "iteration": cur["iteration"] if cur else 0,
                               "steps_completed": sum(1 for x in steps if x["s"] == "succeeded"),
                               "sub_queries": r["sub_queries"]}
            return out
        if r["error_code"]:
            out["error"] = {"code": r["error_code"], "message": r["error_message"]}
        if r["st"] == "completed":
            rep = (await s.execute(text("SELECT content FROM reports WHERE run_id = :i"), {"i": run_id})).scalar()
            counts = dict((await s.execute(text("SELECT status::text, count(*) FROM claims WHERE run_id = :i GROUP BY 1"),
                                           {"i": run_id})).all())
            out.update({
                "iterations_used": r["iterations_used"], "final_score": float(r["final_score"]) if r["final_score"] is not None else None,
                "passed_critique": r["passed_critique"], "completed_at": iso(r["completed_at"]),
                "metrics": {"duration_ms": r["duration_ms"], "tokens_in": r["total_input_tokens"],
                            "tokens_out": r["total_output_tokens"], "total_cost_usd": float(r["total_cost_usd"]),
                            "search_calls": r["search_calls"],
                            "independent_sources_cited": len(rep["sources"]) if rep else 0, "claims_by_status": counts},
                "report": rep})
        else:
            out["completed_at"] = iso(r["completed_at"])
        return out
