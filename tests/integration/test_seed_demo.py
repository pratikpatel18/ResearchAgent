"""The demo seed loads offline and only once (real Postgres; the seed is a real recorded run, D-024)."""
import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from config import get_settings
from scripts.seed_demo_data import load

from .conftest import fresh_seed_copy

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


async def test_the_seed_loads_once_and_shows_a_conflict_and_a_failed_then_passed_revision(tmp_path):
    path, rid = fresh_seed_copy(tmp_path)

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        assert await load(path, sm) is True
        assert await load(path, sm) is False  # idempotent: a second load writes nothing
        async with sm() as s:
            q = lambda sql: s.execute(text(sql), {"r": rid})
            run = (await q("SELECT status::text, outcome::text FROM research_runs WHERE id = :r")).one()
            crits = [r[0] for r in (await q("SELECT passed FROM critiques WHERE run_id = :r ORDER BY iteration")).all()]
            conflicts = (await q("SELECT count(*) FROM claims WHERE run_id = :r AND status = 'conflicting'")).scalar()
            report = (await q("SELECT count(*) FROM reports WHERE run_id = :r")).scalar()
            orphan_calls = (await q("SELECT count(*) FROM llm_calls c LEFT JOIN agent_traces a ON a.id = c.trace_id "
                                    "WHERE c.run_id = :r AND c.trace_id IS NOT NULL AND a.run_id IS DISTINCT FROM :r")).scalar()
            cites = (await q("SELECT count(*) FROM report_citations rc JOIN report_revisions rv ON rv.id = rc.revision_id "
                             "WHERE rv.run_id = :r")).scalar()
        assert tuple(run) == ("completed", "passed") and report == 1 and cites > 0
        assert crits[0] is False and crits[-1] is True and len(crits) >= 2  # failed, then passed
        assert conflicts >= 1 and orphan_calls == 0  # renumbered trace ids still link each LLM call to its step
    finally:
        async with sm() as s:
            await s.execute(text("DELETE FROM research_runs WHERE id = :r"), {"r": rid})
            await s.commit()
        await engine.dispose()
