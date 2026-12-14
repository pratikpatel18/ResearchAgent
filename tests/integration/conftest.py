"""Shared by the API integration tests: the real RunService and Postgres, plus helpers."""
import tempfile
import uuid
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from api.deps import hash_key
from api.main import create_app
from config import get_settings
from services.run_service import RunService


def make_settings(**kw):
    index = Path(tempfile.gettempdir()) / f"ra-test-{uuid.uuid4().hex}.index"  # never the real internal index
    return get_settings().model_copy(update={"llm_provider": "groq", "groq_api_key": SecretStr(""),
                                             "faiss_index_path": str(index), **kw})


@pytest.fixture
async def env():
    """(client, make_key, db) with a clean-up of every key and run the test created."""
    made: dict[str, list] = {"keys": [], "svc": []}
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    stack: list = []

    async def make_key(rate: int = 100, revoked: bool = False) -> str:
        raw = f"test-{uuid.uuid4().hex}"
        async with sm() as s:
            kid = (await s.execute(text("INSERT INTO api_keys (name, key_hash, rate_limit_per_min, revoked_at) VALUES "
                                        "('test', :h, :r, CASE WHEN :rv THEN now() END) RETURNING id"),
                                   {"h": hash_key(raw), "r": rate, "rv": revoked})).scalar_one()
            await s.commit()
        made["keys"].append(kid)
        return raw

    async def client(**settings_kw):
        s = make_settings(**settings_kw)
        svc = RunService.create(s)
        app = create_app(s, svc)
        cm = app.router.lifespan_context(app)
        await cm.__aenter__()
        stack.append((cm, svc))
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t")
        stack.append(c)
        return c, app

    yield client, make_key, sm
    for item in reversed(stack):
        if isinstance(item, httpx.AsyncClient):
            await item.aclose()
        else:
            cm, svc = item
            await svc.aclose()
            await cm.__aexit__(None, None, None)
    async with sm() as s:  # runs created through these keys go with them
        await s.execute(text("DELETE FROM research_runs WHERE api_key_id = ANY(:k)"), {"k": made["keys"]})
        await s.execute(text("DELETE FROM api_keys WHERE id = ANY(:k)"), {"k": made["keys"]})
        await s.commit()
    await engine.dispose()


def is_envelope(r: httpx.Response, status: int, code: str):
    assert r.status_code == status, r.text
    e = r.json()["error"]
    assert e["code"] == code and e["message"] and isinstance(e["details"], list) and e["request_id"].startswith("req_")
    assert "Traceback" not in r.text and "File \"" not in r.text
    return e
