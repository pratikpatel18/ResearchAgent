"""API core against the real Postgres and the real RunService. No LLM and no search are called: the test settings have no
Groq key, so a run started through the API fails in milliseconds (real code path) and spends no tokens."""
import asyncio
import time
import uuid

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from api.deps import hash_key
from api.main import create_app
from config import get_settings
from services import trace_service as ts
from services.run_service import RunService

GOOD = {"query": "Compare 2026 pricing of Notion and Coda", "report_type": "competitor_brief"}


def test_settings(**kw):
    return get_settings().model_copy(update={"llm_provider": "groq", "groq_api_key": SecretStr(""), **kw})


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
        s = test_settings(**settings_kw)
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


async def test_missing_wrong_and_revoked_keys_are_401(env):
    client, make_key, _ = env
    c, _ = await client()
    is_envelope(await c.post("/research", json=GOOD), 401, "UNAUTHORIZED")
    is_envelope(await c.post("/research", json=GOOD, headers={"X-API-Key": "nope"}), 401, "UNAUTHORIZED")
    revoked = await make_key(revoked=True)
    is_envelope(await c.get("/research", headers={"X-API-Key": revoked}), 401, "KEY_REVOKED")
    assert (await c.get("/health")).status_code == 200  # health needs no key


async def test_202_fast_with_links_and_422_for_a_short_query(env):
    client, make_key, _ = env
    c, _ = await client()
    h = {"X-API-Key": await make_key()}
    t0 = time.perf_counter()
    r = await c.post("/research", json=GOOD, headers=h)
    assert time.perf_counter() - t0 < 0.5 and r.status_code == 202, r.text
    b = r.json()
    uuid.UUID(b["run_id"])
    assert b["status"] in ("queued", "running", "failed") and set(b["links"]) == {"self", "stream", "trace", "report"}
    assert b["links"]["self"] == f"/research/{b['run_id']}" and r.headers["X-Request-ID"].startswith("req_")
    assert r.headers["X-RateLimit-Limit"] == "100" and int(r.headers["X-RateLimit-Reset"]) >= 1
    e = is_envelope(await c.post("/research", json={"query": "abc"}, headers=h), 422, "VALIDATION_ERROR")
    assert e["details"][0]["field"] == "query"
    is_envelope(await c.post("/research", content=b"{not json", headers={**h, "content-type": "application/json"}), 400, "BAD_REQUEST")
    is_envelope(await c.post("/research", json={**GOOD, "report_type": "nonsense"}, headers=h), 422, "VALIDATION_ERROR")


async def test_the_eleventh_post_in_a_minute_is_429_with_retry_after(env):
    client, make_key, _ = env
    c, _ = await client()
    h = {"X-API-Key": await make_key(rate=10)}
    codes = [(await c.post("/research", json=GOOD, headers=h)).status_code for _ in range(10)]
    assert codes == [202] * 10
    r = await c.post("/research", json=GOOD, headers=h)
    is_envelope(r, 429, "RATE_LIMITED")
    assert int(r.headers["Retry-After"]) >= 1 and r.headers["X-RateLimit-Remaining"] == "0"
    assert int(r.headers["X-RateLimit-Reset"]) >= 1
    assert (await c.get("/research", headers=h)).status_code == 200  # GETs are not counted


async def test_a_full_queue_is_429_too_many_runs(env):
    client, make_key, _ = env
    c, _ = await client(max_queued_runs=0)
    r = await c.post("/research", json=GOOD, headers={"X-API-Key": await make_key()})
    is_envelope(r, 429, "TOO_MANY_RUNS")
    assert "Retry-After" in r.headers


async def test_idempotency_key_returns_the_same_run_and_a_different_body_conflicts(env):
    client, make_key, sm = env
    c, _ = await client()
    h = {"X-API-Key": await make_key(), "Idempotency-Key": "abc-123"}
    a = await c.post("/research", json=GOOD, headers=h)
    b = await c.post("/research", json=GOOD, headers=h)
    assert a.status_code == b.status_code == 202 and a.json()["run_id"] == b.json()["run_id"]
    is_envelope(await c.post("/research", json={**GOOD, "query": "A different question about Airtable"}, headers=h),
                409, "IDEMPOTENCY_CONFLICT")
    async with sm() as s:
        n = (await s.execute(text("SELECT count(*) FROM research_runs WHERE idempotency_key = 'abc-123' AND id = :i"),
                             {"i": uuid.UUID(a.json()["run_id"])})).scalar_one()
    assert n == 1


async def test_run_response_shapes_failed_running_and_completed(env):
    client, make_key, sm = env
    c, _ = await client()
    h = {"X-API-Key": await make_key()}
    # failed: a real run that cannot start (no LLM key) ends failed with an error object
    r = await c.post("/research?wait=true", json=GOOD, headers=h)
    rid = r.json()["run_id"]
    for _ in range(50):
        d = (await c.get(f"/research/{rid}", headers=h)).json()
        if d["status"] == "failed":
            break
        await asyncio.sleep(0.1)
    assert d["status"] == "failed" and d["outcome"] == "failed" and d["error"]["code"] and d["error"]["message"]
    assert "report" not in d and "progress" not in d and d["links"]["self"] == f"/research/{rid}"
    # running: a run row in the running state with one finished and one running step
    async with sm() as s:
        run = await ts.create_run(s, "shape test running run")
        await ts.update_run_status(s, run, "running")
        t1 = await ts.open_trace(s, run, 1, "retrieval", 0, None, {})
        await ts.close_trace(s, t1, "succeeded", {}, [], 0, 0, 0)
        await ts.open_trace(s, run, 2, "verification", 0, None, {})
    d = (await c.get(f"/research/{run}", headers=h)).json()
    assert d["status"] == "running" and d["progress"]["current_agent"] == "verification"
    assert d["progress"]["steps_completed"] == 1 and "sub_queries" in d["progress"] and "error" not in d
    async with sm() as s:
        await s.execute(text("DELETE FROM research_runs WHERE id = :i"), {"i": run})
        await s.commit()
    # completed: the newest real completed run in the dev database (made by an earlier real run); skipped when none exists
    async with sm() as s:
        done = (await s.execute(text("SELECT r.run_id FROM reports r JOIN research_runs x ON x.id = r.run_id "
                                     "WHERE x.status = 'completed' ORDER BY x.created_at DESC LIMIT 1"))).scalar()
    if done is None:
        pytest.skip("no completed real run in the database to check the completed shape")
    d = (await c.get(f"/research/{done}", headers=h)).json()
    assert d["status"] == "completed" and d["outcome"] in ("passed", "best_effort")
    assert {"iterations_used", "final_score", "passed_critique", "metrics", "report", "warnings"} <= set(d)
    assert {"duration_ms", "total_cost_usd", "search_calls", "claims_by_status"} <= set(d["metrics"])
    assert d["report"]["title"] and d["report"]["sections"] and "error" not in d


async def test_every_error_uses_the_envelope_and_never_leaks_a_stack_trace(env):
    client, make_key, _ = env
    c, app = await client()
    h = {"X-API-Key": await make_key()}

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail")

    is_envelope(await c.get(f"/research/{uuid.uuid4()}", headers=h), 404, "NOT_FOUND")
    is_envelope(await c.get("/no-such-path", headers=h), 404, "NOT_FOUND")
    is_envelope(await c.get("/research/not-a-uuid", headers=h), 422, "VALIDATION_ERROR")
    is_envelope(await c.delete("/research", headers=h), 405, "BAD_REQUEST")  # a wrong method: 405 with the same envelope
    e = is_envelope(await c.get("/boom"), 500, "INTERNAL_ERROR")
    assert "secret internal detail" not in str(e)


async def test_list_filters_sort_and_pagination(env):
    client, make_key, _ = env
    c, _ = await client()
    h = {"X-API-Key": await make_key()}
    for q in ("Airtable list test one", "Coda list test two", "Notion list test three"):
        await c.post("/research?wait=true", json={"query": q}, headers=h)
    r = (await c.get("/research", params={"q": "list test", "limit": 2, "sort": "created_at"}, headers=h)).json()
    assert r["limit"] == 2 and r["offset"] == 0 and len(r["items"]) == 2 and r["total"] >= 3
    assert r["items"][0]["created_at"] <= r["items"][1]["created_at"]
    desc = (await c.get("/research", params={"q": "list test", "limit": 100}, headers=h)).json()["items"]
    assert [i["created_at"] for i in desc] == sorted((i["created_at"] for i in desc), reverse=True)
    page2 = (await c.get("/research", params={"q": "list test", "limit": 2, "offset": 2, "sort": "created_at"}, headers=h)).json()
    assert page2["items"] and page2["items"][0]["run_id"] not in {i["run_id"] for i in r["items"]}
    only = (await c.get("/research", params={"q": "list test", "status": "failed"}, headers=h)).json()
    assert all(i["status"] == "failed" for i in only["items"])
    assert {"run_id", "query", "report_type", "status", "outcome", "final_score", "iterations_used", "duration_ms",
            "total_cost_usd", "created_at", "completed_at"} <= set(desc[0])
    is_envelope(await c.get("/research", params={"sort": "nonsense"}, headers=h), 422, "VALIDATION_ERROR")
    is_envelope(await c.get("/research", params={"limit": 101}, headers=h), 422, "VALIDATION_ERROR")
    is_envelope(await c.get("/research", params={"status": "bogus"}, headers=h), 422, "VALIDATION_ERROR")


async def test_health_is_fast_open_and_reports_its_checks(env):
    client, _, _ = env
    c, _ = await client()
    t0 = time.perf_counter()
    r = await c.get("/health")
    assert time.perf_counter() - t0 < 0.3 and r.status_code == 200
    b = r.json()
    assert b["status"] == "ok" and b["checks"]["database"] == "ok" and b["checks"]["embedding_model"] == "loaded"
    assert b["checks"]["llm_configured"] is False and b["checks"]["search_configured"] is True  # no Groq key in these tests
    assert set(b["checks"]["faiss"]) >= {"status"}


async def test_startup_marks_orphaned_runs_failed_interrupted(env):
    client, make_key, sm = env
    key = await make_key()
    async with sm() as s:
        kid = (await s.execute(text("SELECT id FROM api_keys WHERE key_hash = :h"), {"h": hash_key(key)})).scalar_one()
        run = await ts.create_run(s, "orphan from a dead process", api_key_id=kid)
        await ts.update_run_status(s, run, "running")
    c, _ = await client()  # starting the app runs recover_orphans
    d = (await c.get(f"/research/{run}", headers={"X-API-Key": key})).json()
    assert d["status"] == "failed" and d["error"]["code"] == "INTERRUPTED"


async def test_an_oversized_body_is_413_and_the_module_level_app_exists(env):
    client, make_key, _ = env
    c, _ = await client()
    h = {"X-API-Key": await make_key(), "content-type": "application/json"}
    is_envelope(await c.post("/research", content=b"x" * 1_000_001, headers=h), 413, "PAYLOAD_TOO_LARGE")
    from api.main import app  # what `uvicorn api.main:app` loads
    assert app.title == "Research Agent API"
