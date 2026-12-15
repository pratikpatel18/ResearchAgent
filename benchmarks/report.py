"""Write benchmarks/results.md from the database (docs/EVALUATION.md §6). Every number comes from the benchmark's own
rows and the SQL views; anything not measured yet is written as "not measured", never estimated.

  python -m benchmarks.report <benchmark_id>
"""
import asyncio
import json
import statistics
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

from benchmarks.stats import STATUSES, weighted_grounding, wilson
from db.session import make_engine, make_sessionmaker


def pct(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.0f} % (95 % CI {100 * lo:.0f}–{100 * hi:.0f} %, n={n})" if n else "not measured"


async def gather(bench: uuid.UUID) -> dict[str, Any]:
    sm = make_sessionmaker(make_engine())
    async with sm() as s:
        q = lambda sql: s.execute(text(sql), {"b": bench})
        b = (await q("SELECT name, config, status, created_at, completed_at FROM benchmark_runs WHERE id = :b")).mappings().one()
        items = [dict(r) for r in (await q(
            "SELECT bi.*, r.status::text AS run_status, r.outcome::text AS outcome, r.final_score, r.error_code, "
            "r.total_cost_usd, r.created_at AS run_at, m.first_score FROM benchmark_items bi "
            "JOIN research_runs r ON r.id = bi.research_run_id LEFT JOIN v_run_metrics m ON m.run_id = r.id "
            "WHERE bi.benchmark_id = :b ORDER BY bi.created_at")).mappings().all()]
        summary = dict((await q("SELECT * FROM v_benchmark_summary WHERE benchmark_id = :b")).mappings().first() or {})
        population = {k: v for k, v in (await q(
            "SELECT c.status::text, count(*) FROM benchmark_items bi JOIN claims c ON c.run_id = bi.research_run_id "
            "WHERE bi.benchmark_id = :b GROUP BY 1")).all()}
        labels = [dict(r) for r in (await q(
            "SELECT c.status::text AS status, cl.grounded, cl.error_type FROM benchmark_items bi "
            "JOIN claims c ON c.run_id = bi.research_run_id JOIN claim_labels cl ON cl.claim_id = c.id "
            "WHERE bi.benchmark_id = :b")).mappings().all()]
    return {"bench": dict(b), "items": items, "summary": summary, "population": population, "labels": labels}


def render(bench_id: uuid.UUID, d: dict[str, Any]) -> str:
    b, items, cfg = d["bench"], d["items"], d["bench"]["config"]
    done = [i for i in items if i["run_status"] == "completed"]
    mins = sorted(float(i["pipeline_seconds"]) / 60 for i in done if i["pipeline_seconds"])
    passed = sum(i["outcome"] == "passed" for i in done)
    first = sum(bool(i["first_pass_passed"]) for i in done)
    base = [i for i in items if i["manual_baseline_minutes"] is not None]
    lifts = [float(i["final_score"]) - float(i["first_score"]) for i in done if i["final_score"] is not None
             and i["first_score"] is not None]
    lab = {s: (sum(x["grounded"] for x in d["labels"] if x["status"] == s), sum(x["status"] == s for x in d["labels"]))
           for s in STATUSES}
    n_lab = sum(n for _, n in lab.values())
    k_lab = sum(k for k, _ in lab.values())
    head = weighted_grounding(lab, d["population"])
    errors: dict[str, int] = {}
    for x in d["labels"]:
        if not x["grounded"]:
            errors[x["error_type"] or "other"] = errors.get(x["error_type"] or "other", 0) + 1
    dates = sorted(str(i["run_at"])[:10] for i in items)
    speed = (f"{d['summary']['speedup_x']}× (only the {len(base)} hand-timed questions)" if base and d["summary"].get("speedup_x")
             else "not measured")
    rows = [
        ("Questions run", f"{len(items)} ({len(done)} completed, {len(items) - len(done)} failed)", "failures counted, not retried"),
        ("Pipeline time", (f"median {statistics.median(mins):.1f} min, "
                           f"p95 {mins[max(0, round(0.95 * len(mins)) - 1)]:.1f} min") if mins else "not measured",
         "Groq free tier with an 8,000 tokens/min throttle: time is mostly waiting"),
        ("Manual baseline", f"{statistics.mean(float(i['manual_baseline_minutes']) for i in base):.0f} min (n={len(base)})"
         if base else "not measured", "hand-timed, one person"),
        ("Speed-up", speed, ""),
        ("Final pass rate", pct(passed, len(done)), "critique score ≥ threshold and no hard gate failed"),
        ("First-pass pass rate", pct(first, len(done)), "the first draft passed with no revision"),
        ("Independent sources / report", f"{statistics.mean(i['sources_cited'] for i in done if i['sources_cited'] is not None):.1f}"
         if any(i["sources_cited"] is not None for i in done) else "not measured", "distinct domains cited in the final report"),
        ("Score lift (draft 1 → final)", f"{statistics.mean(lifts):+.3f}" if lifts else "not measured", f"n={len(lifts)}"),
        ("Grounded claims (spot-check)", pct(k_lab, n_lab) if n_lab else "not measured",
         "raw share of the labelled sample" if n_lab else "needs the labelled spot-check"),
        ("Grounded, weighted by status", f"{100 * head:.0f} %" if head is not None else "not measured",
         ("per status: " + ", ".join(f"{s} {pct(*lab[s])}" for s in STATUSES if lab[s][1])) if n_lab else ""),
        ("Labelling errors", ", ".join(f"{k} {v}" for k, v in sorted(errors.items())) or ("none" if n_lab else "not measured"), ""),
        ("Cost / report", "not tracked", "PRICE_* settings are 0 (Groq free tier)"),
    ]
    out = [f"# Benchmark results: {dates[0] if dates else '?'}{' to ' + dates[-1] if dates and dates[-1] != dates[0] else ''}", "",
           (f"Benchmark `{bench_id}` ({b['status']}). Config: {cfg['llm_provider']} `{cfg['llm_model']}` (main) and "
            f"`{cfg['llm_model_fast']}` (fast), prompts {json.dumps(cfg['prompts'])}, pass threshold {cfg['pass_threshold']}, "
            f"max revisions {cfg['max_revisions']}, code commit `{cfg['code_commit'][:7]}`. n = {len(items)} questions, "
            f"{n_lab} spot-checked claims."), "", "| Metric | Value | Notes |", "|---|---|---|"]
    out += [f"| {m} | {v} | {n} |" for m, v, n in rows]
    out += ["", "## Per question", "", "| id | question | outcome | score | min | sources | revisions |", "|---|---|---|---|---|---|---|"]
    for i in items:
        note = json.loads(i["evaluator_notes"])
        out.append(f"| {note['id']} | {i['query'][:60]} | {i['run_status']}/{i['outcome'] or i['error_code']} | "
                   f"{i['final_score'] or ''} | {float(i['pipeline_seconds']) / 60:.0f} | {i['sources_cited'] if i['sources_cited'] is not None else ''} | "
                   f"{i['iterations_used'] if i['iterations_used'] is not None else ''} |" if i["pipeline_seconds"] else
                   f"| {note['id']} | {i['query'][:60]} | {i['run_status']}/{i['outcome'] or i['error_code']} | | | | |")
    out += ["", "## Limitations", "",
            ("Small n · questions written by the author · one run per question on one date range (web content drifts) · "
             "the manual baseline was timed by one person · the labeller knows the pipeline · the same model family "
             "extracts, judges and critiques · times are dominated by free-tier rate limits, not by the pipeline.")]
    return "\n".join(out) + "\n"


async def main(bench: str) -> int:
    bid = uuid.UUID(bench)
    path = Path(__file__).with_name("results.md")
    path.write_text(render(bid, await gather(bid)), encoding="utf8")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(asyncio.run(main(sys.argv[1])))
