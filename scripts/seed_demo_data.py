"""Demo data for the dashboard, with zero API spend and no invented results (D-022, D-024).

    python -m scripts.seed_demo_data                  # load db/seed/demo_run.json into the database (offline, idempotent)
    python -m scripts.seed_demo_data --export RUN_ID  # write a real, finished run (and every row under it) to that file

The seed is a real run recorded on Groq, not a hand-written example: its claims, conflicts, revisions and critiques
are what the agents actually produced. Exported text is redacted (secrets, provider organisation ids).
"""
import argparse
import asyncio
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

from db.session import make_engine, make_sessionmaker
from services.logging_setup import redact

SEED = Path(__file__).resolve().parent.parent / "db" / "seed" / "demo_run.json"
_ORG = re.compile(r"org_[0-9a-z]{6,}")

# load order follows the foreign keys; WHERE picks the rows that belong to one run
TABLES: list[tuple[str, str]] = [
    ("research_runs", "id = :r"),
    ("agent_traces", "run_id = :r"),
    ("sources", "run_id = :r"),
    ("source_chunks", "run_id = :r"),
    ("claims", "run_id = :r"),
    ("claim_evidence", "claim_id IN (SELECT id FROM claims WHERE run_id = :r)"),
    ("report_revisions", "run_id = :r"),
    ("critiques", "run_id = :r"),
    ("reports", "run_id = :r"),
    ("report_citations", "revision_id IN (SELECT id FROM report_revisions WHERE run_id = :r)"),
    ("llm_calls", "run_id = :r"),
    ("run_events", "run_id = :r"),
]
# links that may not exist in another database: cleared on load (self-links are put back after every row is in)
CLEAR = {"research_runs": ["api_key_id"], "sources": ["document_id", "duplicate_of"],
         "source_chunks": ["document_id", "origin_chunk_id"]}
RELINK = {"sources": "duplicate_of"}
# number-id tables: the database assigns new ids (copied ids would collide with its sequences); references follow them
NUMBER_IDS = {"agent_traces", "claim_evidence", "report_citations", "llm_calls", "run_events"}
REMAP = {"llm_calls": {"trace_id": "agent_traces"}}


def scrub(value: Any) -> Any:
    if isinstance(value, str):
        return _ORG.sub("org_redacted", redact(value))
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    return value


async def export(run_id: uuid.UUID, path: Path = SEED) -> dict[str, int]:
    engine = make_engine()
    try:
        async with make_sessionmaker(engine)() as s:
            run = (await s.execute(text("SELECT status::text FROM research_runs WHERE id = :r"), {"r": run_id})).scalar()
            if run != "completed":
                raise SystemExit(f"run {run_id} is {run or 'not found'}; only a completed run can be a demo seed")
            data = {t: [scrub(r[0]) for r in (await s.execute(text(f"SELECT row_to_json(x) FROM {t} x WHERE {w}"),
                                                             {"r": run_id})).all()] for t, w in TABLES}
    finally:
        await engine.dispose()
    data["research_runs"][0]["api_key_id"] = None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"run_id": str(run_id), "tables": data}, indent=1, ensure_ascii=False), encoding="utf8")
    return {t: len(v) for t, v in data.items()}


async def load(path: Path = SEED, sm: Any = None) -> bool:
    """Insert the seed run. False (and nothing written) when it is already in the database."""
    seed = json.loads(path.read_text(encoding="utf8"))
    engine = None
    if sm is None:
        engine = make_engine()
        sm = make_sessionmaker(engine)
    try:
        async with sm() as s:
            if (await s.execute(text("SELECT 1 FROM research_runs WHERE id = :r"), {"r": seed["run_id"]})).first():
                return False
            relink: list[tuple[str, str, Any, Any]] = []
            new_ids: dict[str, dict[Any, Any]] = {}
            for table, _ in TABLES:
                cols = ", ".join(r[0] for r in (await s.execute(text(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = :t AND column_name <> 'id' "
                    "ORDER BY ordinal_position"), {"t": table})).all())
                for row in seed["tables"][table]:
                    if table in RELINK and row.get(RELINK[table]):
                        relink.append((table, RELINK[table], row["id"], row[RELINK[table]]))
                    row = {**row, **dict.fromkeys(CLEAR.get(table, []))}
                    for col, target in REMAP.get(table, {}).items():
                        row[col] = new_ids.get(target, {}).get(row[col])
                    pick = cols if table in NUMBER_IDS else f"id, {cols}"
                    new = (await s.execute(text(f"INSERT INTO {table} ({pick}) SELECT {pick} FROM "
                                                f"json_populate_record(NULL::{table}, CAST(:row AS json)) RETURNING id"),
                                           {"row": json.dumps(row)})).scalar_one()
                    new_ids.setdefault(table, {})[row["id"]] = new
            for table, col, rid, target in relink:
                await s.execute(text(f"UPDATE {table} SET {col} = :t WHERE id = :i"), {"t": target, "i": rid})
            await s.commit()
        return True
    finally:
        if engine is not None:
            await engine.dispose()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export", metavar="RUN_ID", type=uuid.UUID, help="write this completed run to the seed file")
    a = ap.parse_args()
    if a.export:
        counts = asyncio.run(export(a.export))
        print(f"exported run {a.export} to {SEED}: " + ", ".join(f"{t} {n}" for t, n in counts.items()))
        return 0
    if not SEED.exists():
        print(f"no seed file at {SEED}; create one with --export RUN_ID", file=sys.stderr)
        return 1
    print("seeded the demo run" if asyncio.run(load()) else "the demo run is already in the database; nothing to do")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
