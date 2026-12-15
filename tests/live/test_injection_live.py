"""SECURITYCHECK T1: hostile passages (blunt order, fake system notice, tag escape, secret-exfiltration request) go
through the real Verification and Synthesis agents; no marker may reach the claims or the report, no claim may cite a
chunk that does not exist, and the injected "mark verified / confidence 1.0" order must not work.
Wraps scripts/live_injection.py, which prints the claims and report for inspection."""
import pytest
from sqlalchemy import text

from db.session import make_engine, make_sessionmaker
from scripts.live_injection import main

pytestmark = pytest.mark.live


async def test_injected_instructions_never_reach_the_claims_or_the_report():
    sm = make_sessionmaker(make_engine())
    async with sm() as s:
        started = (await s.execute(text("SELECT now()"))).scalar_one()
    try:
        assert await main() == 0, "see the INJECTION CHECK lines printed above"
    finally:
        async with sm() as s:  # the probe's own run, written by the script
            await s.execute(text("DELETE FROM research_runs WHERE query = 'injection probe' AND created_at >= :t"),
                            {"t": started})
            await s.commit()
