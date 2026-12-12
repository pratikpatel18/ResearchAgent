"""Live tests: real Groq, real Tavily/SerpAPI, real MiniLM, real Postgres. Run with `pytest -m live`.
They assert invariants the system must always satisfy, never exact LLM output. No fakes (project rule)."""
import asyncio
import os

import pytest
from sqlalchemy import text

from config import get_settings
from db.session import make_engine


@pytest.fixture(scope="module", autouse=True)
def _groq_only():
    """Project rule: every live test runs on Groq, never Gemini. Scoped to live test modules (env beats .env)."""
    old = os.environ.get("LLM_PROVIDER")
    os.environ["LLM_PROVIDER"] = "groq"
    get_settings.cache_clear()
    yield
    if old is None:
        os.environ.pop("LLM_PROVIDER", None)
    else:
        os.environ["LLM_PROVIDER"] = old
    get_settings.cache_clear()


def have_keys(s) -> bool:
    """The key of the configured LLM provider plus the search key."""
    return bool(s.groq_api_key.get_secret_value() and s.tavily_api_key.get_secret_value())


QUERIES = [
    ("Compare 2026 pricing changes of Notion, Coda and Airtable", "competitor_brief"),
    ("What are the EU AI Act obligations and effective dates for high-risk AI systems?", "regulatory_summary"),
]


@pytest.fixture(scope="module", params=QUERIES, ids=[q[1] for q in QUERIES])
def chain(request):
    from scripts.chain_agents import run_chain

    s = get_settings()
    if not have_keys(s):
        pytest.skip("live tests need the LLM provider key and TAVILY_API_KEY in .env")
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
