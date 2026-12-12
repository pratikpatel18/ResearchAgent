"""Live tests: real Gemini, real Tavily/SerpAPI, real MiniLM, real Postgres. Run with `pytest -m live`.
They assert invariants the system must always satisfy, never exact LLM output. No fakes (project rule)."""
import asyncio

import pytest
from sqlalchemy import text

from config import get_settings
from db.session import make_engine

QUERIES = [
    ("Compare 2026 pricing changes of Notion, Coda and Airtable", "competitor_brief"),
    ("What are the EU AI Act obligations and effective dates for high-risk AI systems?", "regulatory_summary"),
]


@pytest.fixture(scope="module", params=QUERIES, ids=[q[1] for q in QUERIES])
def chain(request):
    from scripts.chain_agents import run_chain

    s = get_settings()
    if not s.gemini_api_key.get_secret_value() or not s.tavily_api_key.get_secret_value():
        pytest.skip("live tests need GEMINI_API_KEY and TAVILY_API_KEY in .env")
    query, rtype = request.param
    state, llm, rid = asyncio.run(run_chain(query, rtype))
    return {"state": state, "llm": llm, "rid": rid, "report_type": rtype}


def db(sql: str, **params):
    """Run one read query against the dev database (own engine, own loop)."""
    async def go():
        engine = make_engine()
        try:
            async with engine.connect() as c:
                return [dict(r) for r in (await c.execute(text(sql), params)).mappings().all()]
        finally:
            await engine.dispose()

    return asyncio.run(go())
