"""Spot-check of claims (docs/EVALUATION.md §3 step 4 and §4): a fixed-seed, stratified sample of ~50 claims from a
benchmark's runs, labelled by a person against the passages each claim cites.

  python -m benchmarks.spot_check --sample <benchmark_id>          writes benchmarks/spot_check_<id8>.csv
  (open the CSV, fill `grounded` with y or n, and `error_type` for every n: false_verified, false_conflict,
   wrong_chunk or other; mark ambiguous cases n with a note: do not be generous)
  python -m benchmarks.spot_check --import benchmarks/spot_check_<id8>.csv   writes the labels to claim_labels

The CSV shows the claim and its supporting passages only, never the pipeline's verdict reasoning, so the labeller
judges the passage, not the model's rationale.
"""
import argparse
import asyncio
import csv
import sys
import uuid
from pathlib import Path

from sqlalchemy import text

from benchmarks.stats import sample
from db.session import make_engine, make_sessionmaker

COLS = ["claim_id", "query_id", "claim_ref", "status", "claim", "cited_passages", "grounded", "error_type", "notes"]
ERRORS = {"false_verified", "false_conflict", "wrong_chunk", "other"}


async def make_sample(bench: str, n: int, seed: int) -> int:
    sm = make_sessionmaker(make_engine())
    async with sm() as s:
        claims = [dict(r) for r in (await s.execute(text(
            "SELECT c.id AS claim_id, bi.evaluator_notes::json->>'id' AS query_id, c.claim_ref, c.status::text AS status, "
            "c.text AS claim FROM benchmark_items bi JOIN claims c ON c.run_id = bi.research_run_id "
            "WHERE bi.benchmark_id = :b"), {"b": uuid.UUID(bench)})).mappings().all()]
        picked = sample(claims, n, seed)
        for c in picked:
            rows = (await s.execute(text(
                "SELECT sc.chunk_ref, sc.text FROM claim_evidence e JOIN source_chunks sc ON sc.id = e.chunk_id "
                "WHERE e.claim_id = :c AND e.stance = 'supports' ORDER BY sc.chunk_ref"), {"c": c["claim_id"]})).all()
            c["cited_passages"] = "\n\n".join(f"[{ref}] {body}" for ref, body in rows) or "(no supporting passage stored)"
    out = Path(__file__).with_name(f"spot_check_{bench[:8]}.csv")
    with out.open("w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig: Excel opens it with the right characters
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        for c in picked:
            w.writerow({k: c.get(k, "") for k in COLS})
    counts = {s: sum(c["status"] == s for c in picked) for s in ("verified", "low_confidence", "conflicting")}
    print(f"{len(picked)} of {len(claims)} claims sampled (seed {seed}) {counts} -> {out}")
    return 0


async def import_labels(path: str) -> int:
    rows = list(csv.DictReader(Path(path).read_text(encoding="utf-8-sig").splitlines()))
    bad = [r["claim_ref"] for r in rows if r["grounded"].strip().lower() not in ("y", "n")
           or (r["grounded"].strip().lower() == "n" and r["error_type"].strip() not in ERRORS)]
    if bad:
        print(f"fill `grounded` (y/n) on every row and a valid error_type on every n first: {bad[:10]}")
        return 2
    sm = make_sessionmaker(make_engine())
    async with sm() as s:
        for r in rows:
            g = r["grounded"].strip().lower() == "y"
            await s.execute(text(
                "INSERT INTO claim_labels (claim_id, grounded, error_type, notes) VALUES (:i, :g, :e, :n) "
                "ON CONFLICT (claim_id) DO UPDATE SET grounded = :g, error_type = :e, notes = :n, labeled_at = now()"),
                {"i": uuid.UUID(r["claim_id"]), "g": g, "e": None if g else r["error_type"].strip(),
                 "n": r["notes"].strip() or None})
        await s.commit()
    print(f"{len(rows)} labels saved ({sum(r['grounded'].strip().lower() == 'y' for r in rows)} grounded)")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--sample", metavar="BENCHMARK_ID")
    g.add_argument("--import", dest="path", metavar="CSV")
    p.add_argument("-n", type=int, default=50)
    p.add_argument("--seed", type=int, default=17)
    a = p.parse_args(argv)
    return asyncio.run(make_sample(a.sample, a.n, a.seed) if a.sample else import_labels(a.path))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main(sys.argv[1:]))
