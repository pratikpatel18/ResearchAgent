"""Hand-check helper: for the latest run, does every 'supports' chunk contain the claim's key numbers/dates?"""
import asyncio
import re
import sys

from sqlalchemy import text

from db.session import make_engine, make_sessionmaker

sys.stdout.reconfigure(encoding="utf-8")
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]


def keys(claim: str) -> list[str]:
    """Numbers and years that must appear in a supporting passage (dates as the month name + year)."""
    out = [m.replace(",", "") for m in re.findall(r"\$?\d[\d,]*(?:\.\d+)?%?", claim)]
    return [k for k in out if len(re.sub(r"\D", "", k)) >= 2]  # a lone digit matches anywhere


async def main() -> None:
    sm = make_sessionmaker(make_engine())
    async with sm() as s:
        rid = (await s.execute(text("SELECT id FROM research_runs ORDER BY created_at DESC LIMIT 1"))).scalar_one()
        rows = (await s.execute(text(
            "SELECT c.claim_ref, c.status, c.text, sc.chunk_ref, e.stance, sc.text AS body FROM claims c "
            "JOIN claim_evidence e ON e.claim_id=c.id JOIN source_chunks sc ON sc.id=e.chunk_id "
            "WHERE c.run_id=:r AND e.stance='supports' ORDER BY c.id"), {"r": rid})).mappings().all()
    bad = 0
    for r in rows:
        body = r["body"].replace(",", "").lower()
        miss = [k for k in keys(r["text"]) if k.lower() not in body]
        if miss:
            bad += 1
            print(f"{r['claim_ref']} [{r['status']}] {r['chunk_ref']} lacks {miss}: {r['text'][:80]}")
    print(f"\n{len(rows)} support links checked, {bad} lack a key number/date from the claim")


asyncio.run(main())
