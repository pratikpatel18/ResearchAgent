"""GET /metrics/summary: the resume metrics, from the run metric view."""
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text

from api.deps import Caller, authenticate

router = APIRouter(prefix="/metrics", tags=["metrics"])


@router.get("/summary")
async def summary(request: Request, from_: datetime | None = Query(None, alias="from"), to: datetime | None = None,
                  report_type: Literal["competitor_brief", "sales_call_prep", "regulatory_summary"] | None = None,
                  _: Caller = Depends(authenticate)) -> dict[str, Any]:
    where = ["TRUE"]
    p: dict[str, Any] = {}
    for name, val, expr in (("f", from_, "r.created_at >= :f"), ("t", to, "r.created_at <= :t"),
                            ("rt", report_type, "r.report_type::text = :rt")):
        if val is not None:
            where.append(expr)
            p[name] = val
    sql = ("SELECT count(*) AS runs, round(avg(m.duration_ms)/1000.0, 1) AS avg_seconds_per_report, "
           "round((percentile_cont(0.5) WITHIN GROUP (ORDER BY m.duration_ms) / 1000.0)::numeric, 1) AS p50_seconds, "
           "round(avg(m.independent_sources_cited), 2) AS avg_sources_per_report, "
           "round(100.0 * avg(m.first_pass_passed::int), 1) AS first_pass_rate_pct, round(avg(m.iterations_used), 2) AS avg_iterations, "
           "round(avg(m.total_cost_usd), 3) AS avg_cost_usd, round(avg(m.final_score - m.first_score), 3) AS avg_score_lift "
           "FROM v_run_metrics m JOIN research_runs r ON r.id = m.run_id WHERE " + " AND ".join(where))
    async with request.app.state.sessionmaker() as s:
        row = (await s.execute(text(sql), p)).mappings().one()
    return {**{k: (float(v) if v is not None and k != "runs" else v) for k, v in row.items()},
            "window": {"from": from_.isoformat() if from_ else None, "to": to.isoformat() if to else None}}
