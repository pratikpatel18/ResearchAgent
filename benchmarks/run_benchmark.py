"""Run the benchmark question set for real (docs/EVALUATION.md §3), one question at a time, resumable across days.

  python -m benchmarks.run_benchmark                       start a new benchmark (prints its id)
  python -m benchmarks.run_benchmark --resume <id>         continue: runs only the questions without a result yet
  python -m benchmarks.run_benchmark --resume <id> --max-runs 1
  python -m benchmarks.run_benchmark --baseline <id> q01 95   record a hand-timed manual baseline (minutes)

The config (commit, prompt versions, models, thresholds) is frozen when a benchmark starts; resuming on a different
config is refused. A run stopped by Groq's daily limit is not a result: it is not recorded and the script stops, so the
question runs again on the next resume. Every other outcome, failures included, is recorded as it happened.
"""
import argparse
import asyncio
import json
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import text

from benchmarks.stats import config_changes
from config import get_settings
from services.run_service import RunService

ROOT = Path(__file__).resolve().parent.parent
QUERIES = Path(__file__).with_name("queries.yaml")
DAILY_CAP = re.compile(r"per day|\(TPD\)|\(RPD\)")
PIPELINE = ["agents", "graph", "tools", "schemas", "services", "prompts", "db", "config.py", "config"]  # what a run executes


def load_queries() -> list[dict[str, Any]]:
    qs: list[dict[str, Any]] = yaml.safe_load(QUERIES.read_text(encoding="utf8"))["queries"]
    assert len({q["id"] for q in qs}) == len(qs), "duplicate query ids"
    return qs


def current_config() -> dict[str, Any]:
    s = get_settings()
    git = lambda *a: subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    prompts = {p.stem: p.read_text(encoding="utf8").splitlines()[0].removeprefix("# version:").strip()
               for p in sorted((ROOT / "prompts").glob("*.md"))}
    # code_commit = last commit that changed the pipeline: a docs-only commit between benchmark days does not block a resume
    return {"commit": git("rev-parse", "HEAD"), "code_commit": git("log", "-1", "--format=%H", "--", *PIPELINE),
            "dirty": bool(git("status", "--porcelain", "--", *PIPELINE)),
            "prompts": prompts, "llm_provider": s.llm_provider, "llm_model": s.llm_model,
            "llm_model_fast": s.llm_model_fast, "pass_threshold": s.critique_pass_threshold,
            "max_revisions": s.max_revisions, "llm_tpm_limit": s.llm_tpm_limit,
            "embedding_model": s.embedding_model, "queries_file_lines": len(QUERIES.read_text(encoding="utf8").splitlines())}


async def record(svc: RunService, bench: uuid.UUID, q: dict[str, Any], rid: uuid.UUID) -> str:
    async with svc.sm() as s:
        run = (await s.execute(text("SELECT status, outcome, error_code, error_message, duration_ms FROM research_runs "
                                    "WHERE id = :r"), {"r": rid})).mappings().one()
        if run["status"] == "failed" and DAILY_CAP.search(run["error_message"] or ""):
            return "daily_cap"
        m = (await s.execute(text("SELECT independent_sources_cited, first_pass_passed, iterations_used "
                                  "FROM v_run_metrics WHERE run_id = :r"), {"r": rid})).mappings().first() or {}
        note = json.dumps({"id": q["id"], "status": run["status"], "outcome": run["outcome"],
                           "error_code": run["error_code"]})
        await s.execute(text(
            "INSERT INTO benchmark_items (benchmark_id, query, research_run_id, pipeline_seconds, sources_cited, "
            "first_pass_passed, iterations_used, evaluator_notes) VALUES (:b, :q, :r, :sec, :src, :fp, :it, :n)"),
            {"b": bench, "q": q["query"], "r": rid, "sec": (run["duration_ms"] or 0) / 1000 if run["duration_ms"] else None,
             "src": m.get("independent_sources_cited"), "fp": m.get("first_pass_passed"),
             "it": m.get("iterations_used"), "n": note})
        await s.commit()
    return f"{run['status']}/{run['outcome']} {run['error_code'] or ''}".strip()


async def run(args: argparse.Namespace) -> int:
    queries, cfg = load_queries(), current_config()
    if cfg["dirty"] and not args.allow_dirty:
        print("Pipeline code or prompts have uncommitted changes: commit them first, so the benchmark names an exact commit.")
        return 2
    svc = RunService.create()
    try:
        async with svc.sm() as s:
            if args.resume:
                bench = uuid.UUID(args.resume)
                frozen = (await s.execute(text("SELECT config FROM benchmark_runs WHERE id = :b"), {"b": bench})).scalar()
                if frozen is None:
                    print(f"no benchmark {bench}")
                    return 2
                changed = [k for k in config_changes(frozen, cfg) if k not in ("dirty", "commit")]
                if changed:
                    print(f"refusing to resume: the config changed since the benchmark froze it: {changed}")
                    return 2
            else:
                bench = (await s.execute(text(
                    "INSERT INTO benchmark_runs (name, description, config, status) VALUES (:n, :d, CAST(:c AS jsonb), "
                    "'running') RETURNING id"), {"n": args.name, "d": f"{len(queries)} queries from queries.yaml",
                                                 "c": json.dumps(cfg)})).scalar_one()
                await s.commit()
                print(f"benchmark {bench} started; resume with: python -m benchmarks.run_benchmark --resume {bench}")
            done = {json.loads(n)["id"] for (n,) in (await s.execute(text(
                "SELECT evaluator_notes FROM benchmark_items WHERE benchmark_id = :b"), {"b": bench})).all()}
        todo = [q for q in queries if q["id"] not in done]
        print(f"{len(done)} done, {len(todo)} to go")
        for i, q in enumerate(todo[: args.max_runs]):
            rid = await svc.submit(q["query"], q["report_type"], metadata={"benchmark_id": str(bench), "query_id": q["id"]})
            print(f"[{i + 1}] {q['id']} run {rid}: {q['query']}", flush=True)
            await svc.wait(rid)
            result = await record(svc, bench, q, rid)
            print(f"    -> {result}", flush=True)
            if result == "daily_cap":
                print("Groq's daily limit was reached: this question is NOT recorded and runs again on the next resume.")
                return 3
        async with svc.sm() as s:
            left = len(queries) - (await s.execute(text("SELECT count(*) FROM benchmark_items WHERE benchmark_id = :b"),
                                                   {"b": bench})).scalar_one()
            if left == 0:
                await s.execute(text("UPDATE benchmark_runs SET status = 'completed', completed_at = now() WHERE id = :b"),
                                {"b": bench})
                await s.commit()
        print(f"benchmark {bench}: {left} question(s) left")
        return 0
    finally:
        await svc.aclose()


async def baseline(bench: str, qid: str, minutes: float) -> int:
    q = next((q for q in load_queries() if q["id"] == qid), None)
    if q is None:
        print(f"no query {qid}")
        return 2
    svc = RunService.create()
    try:
        async with svc.sm() as s:
            n = (await s.execute(text("UPDATE benchmark_items SET manual_baseline_minutes = :m WHERE benchmark_id = :b "
                                      "AND query = :q"), {"m": minutes, "b": uuid.UUID(bench), "q": q["query"]})).rowcount
            await s.commit()
        print(f"{qid}: manual baseline {minutes} min recorded" if n else f"{qid} has no result yet: run it first")
        return 0 if n else 2
    finally:
        await svc.aclose()


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--resume", metavar="BENCHMARK_ID")
    p.add_argument("--max-runs", type=int, default=99, help="stop after this many questions (spread over days)")
    p.add_argument("--name", default="benchmark")
    p.add_argument("--allow-dirty", action="store_true", help="only for a dry run; a real benchmark needs a commit")
    p.add_argument("--baseline", nargs=3, metavar=("BENCHMARK_ID", "QUERY_ID", "MINUTES"))
    a = p.parse_args(argv)
    if a.baseline:
        return asyncio.run(baseline(a.baseline[0], a.baseline[1], float(a.baseline[2])))
    return asyncio.run(run(a))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main(sys.argv[1:]))
