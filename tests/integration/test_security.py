"""Security checks from docs/SECURITYCHECK.md §4 that had no test yet, against the real app and the real database.
No LLM or search is called: the test settings have no Groq key, so a submitted run fails at its first LLM call."""
import asyncio
import logging
import uuid
from pathlib import Path

from pydantic import SecretStr
from sqlalchemy import text

from api.main import DASHBOARD_ORIGIN
from services.logging_setup import JsonFormatter

from .conftest import is_envelope

GOOD = {"query": "Compare 2026 pricing of Notion and Coda", "report_type": "competitor_brief"}
Z = "00000000-0000-0000-0000-000000000000"
# Schema-only pages FastAPI serves; the API shape is public in the repo anyway (accepted risk, SECURITYCHECK.md §6)
OPEN = {"/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}


async def test_every_route_except_health_and_the_docs_pages_needs_a_key(env):
    client, _, _ = env
    c, app = await client()
    calls = [(m.upper(), p) for p, ops in app.openapi()["paths"].items() for m in ops]
    assert len(calls) >= 19
    for method, path in calls:
        r = await c.request(method, path.replace("{run_id}", Z).replace("{document_id}", Z).replace("{claim_ref}", "K1"))
        if path in OPEN:
            assert r.status_code == 200, path
        else:
            is_envelope(r, 401, "UNAUTHORIZED")
    others = {r.path for r in app.routes if hasattr(r, "path")} - set(app.openapi()["paths"])  # routes outside the schema
    open_now = {p for p in others if "{" not in p and (await c.get(p)).status_code == 200}
    assert open_now <= OPEN, f"a new route answers without a key: {sorted(open_now - OPEN)}"


async def test_cors_answers_only_the_dashboard_origin(env):
    client, _, _ = env
    c, _ = await client()
    pre = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-api-key"}
    ok = await c.options("/research", headers={"Origin": DASHBOARD_ORIGIN, **pre})
    assert ok.headers.get("access-control-allow-origin") == DASHBOARD_ORIGIN
    evil = await c.options("/research", headers={"Origin": "https://evil.example", **pre})
    assert "access-control-allow-origin" not in evil.headers
    simple = await c.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in simple.headers


async def test_an_oversized_query_is_422(env):
    client, make_key, _ = env
    c, _ = await client()
    h = {"X-API-Key": await make_key()}
    e = is_envelope(await c.post("/research", json={**GOOD, "query": "x" * 2001}, headers=h), 422, "VALIDATION_ERROR")
    assert e["details"][0]["field"] == "query"


async def test_a_binary_file_named_txt_is_refused_and_a_path_like_filename_writes_nothing(env, tmp_path):
    client, make_key, db = env
    c, _ = await client(max_upload_mb=1, faiss_index_path=str(tmp_path / "kb.index"))
    h = {"X-API-Key": await make_key()}
    exe = b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00" + bytes(range(256)) * 8  # a PE header + binary
    r = await c.post("/documents", files={"file": ("invoice.txt", exe)}, data={"doc_type": "other"}, headers=h)
    assert r.status_code in (415, 422) and r.json()["error"]["code"]
    async with db() as s:
        assert (await s.execute(text("SELECT count(*) FROM documents WHERE filename = 'invoice.txt' "
                                     "AND deleted_at IS NULL"))).scalar_one() == 0
    target = tmp_path / "escaped.txt"
    name = f"..{'/'}..{'/'}{target}"  # a traversal-looking name must only ever be stored as text
    body = b"Our internal pricing note: the team plan is reviewed every quarter by finance and procurement."
    r = await c.post("/documents", files={"file": (name, body)}, data={"doc_type": "other"}, headers=h)
    assert r.status_code == 201, r.text
    assert not target.exists() and not Path(name).exists()
    await c.delete(f"/documents/{r.json()['document_id']}", headers=h)


async def test_no_secret_reaches_logs_responses_or_the_database_during_a_run(env, caplog):
    """Canary values for every secret setting; a run is submitted, fails at its first LLM call (no Groq key), and every
    log record, HTTP body and stored row of that run is searched for them."""
    client, make_key, db = env
    canary = {"tavily_api_key": f"tvly-canary-{uuid.uuid4().hex}", "serpapi_api_key": f"serp-canary-{uuid.uuid4().hex}",
              "gemini_api_key": f"gem-canary-{uuid.uuid4().hex}"}
    caplog.set_level(logging.DEBUG)
    canary["api_key"] = f"apikey-canary-{uuid.uuid4().hex}"  # the env key the app seeds as its first API key
    c, app = await client(**{k: SecretStr(v) for k, v in canary.items()})
    raw_key = await make_key()
    db_password = app.state.settings.postgres_password.get_secret_value()
    # a short password (CI's is "ci") also occurs inside ordinary words ("pricing"), so it cannot be searched for
    secrets = [*canary.values(), raw_key, *([db_password] if len(db_password) >= 8 else [])]
    h = {"X-API-Key": raw_key}
    bodies = [await c.post("/research", json=GOOD, headers=h)]
    rid = bodies[0].json()["run_id"]
    for _ in range(100):  # the run fails fast; wait for it to close
        r = await c.get(f"/research/{rid}", headers=h)
        if r.json()["status"] in ("failed", "completed", "cancelled"):
            break
        await asyncio.sleep(0.1)
    bodies += [r, await c.get(f"/research/{rid}/trace", headers=h), await c.get("/research?limit=5", headers=h),
               await c.post("/research", json={"query": "abc"}, headers=h), await c.get("/health")]
    assert r.json()["status"] == "failed" and r.json()["error"]["code"]  # the real failure path ran
    async with db() as s:
        stored = (await s.execute(text(
            "SELECT row_to_json(x)::text FROM research_runs x WHERE id = :r UNION ALL "
            "SELECT row_to_json(x)::text FROM run_events x WHERE run_id = :r UNION ALL "
            "SELECT row_to_json(x)::text FROM agent_traces x WHERE run_id = :r UNION ALL "
            "SELECT row_to_json(x)::text FROM llm_calls x WHERE run_id = :r"), {"r": rid})).scalars().all()
    fmt = JsonFormatter()  # what the app's handler actually writes
    logs = [fmt.format(rec) for rec in caplog.records]
    ours = [rec.getMessage() for rec in caplog.records if rec.name == "services.run_service"]  # the app's own lines
    assert any("run started" in x for x in ours) and any("run finished: failed" in x for x in ours)
    assert stored and len(stored) >= 2
    for haystack, where in ((logs, "logs"), ([b.text for b in bodies], "responses"), (stored, "database")):
        for secret in secrets:
            assert not any(secret in item for item in haystack), f"a secret leaked into the {where}"


async def test_provider_keys_and_org_ids_are_redacted_wherever_error_text_is_stored(env):
    """Error text from providers is stored and served by the API; a Groq-style key and org id must never be in it."""
    from services import trace_service as ts
    from services.llm_client import make_db_recorder

    _, _, db = env
    org, key = "org_" + "01abcdefghijklmnopqrstuvwx", "gsk_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
    err = f'429: {{"error":{{"message":"Rate limit for `openai/gpt-oss-120b` in organization `{org}`"}}}} key {key}'
    async with db() as s:
        rid = await ts.create_run(s, "redaction check run")
        tid = await ts.open_trace(s, rid, 1, "retrieval", 0, None, {})
        await ts.close_trace(s, tid, "failed", {}, [], 0, 0, 0.0, error=err)
        await ts.insert_event(s, rid, "error", {"code": "LLM_FAILURE", "message": err, "tricky": 'password=a\\"b'})
        await ts.finish_run(s, rid, "failed", "failed", error_code="LLM_FAILURE", error_message=err, final_score=None,
                            passed=None, iterations=0, warnings=[{"code": "x", "detail": err}], tokens_in=0,
                            tokens_out=0, cost_usd=0.0)
    await make_db_recorder(db, rid)({"purpose": "decompose", "model": "m", "temperature": None, "prompt_tokens": 0,
                                     "completion_tokens": 0, "cost_usd": 0.0, "success": False, "error": err})
    async with db() as s:
        stored = (await s.execute(text(
            "SELECT error_message || warnings::text FROM research_runs WHERE id = :r UNION ALL "
            "SELECT data::text FROM run_events WHERE run_id = :r UNION ALL "
            "SELECT error FROM agent_traces WHERE run_id = :r UNION ALL "
            "SELECT error FROM llm_calls WHERE run_id = :r"), {"r": rid})).scalars().all()
        await s.execute(text("DELETE FROM research_runs WHERE id = :r"), {"r": rid})
        await s.commit()
    assert len(stored) == 4 and all("[REDACTED]" in x and "Rate limit" in x for x in stored)  # kept useful, not wiped
    assert not any(org in x or key in x for x in stored)
