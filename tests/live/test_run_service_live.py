"""RunService on real runs: lifecycle, events, persistence, totals, queueing and cancel. No fakes."""
import asyncio
import itertools

import pytest
from sqlalchemy import text

from config import get_settings
from services.run_service import RunService, TooManyRuns
from tests.live.conftest import db

pytestmark = pytest.mark.live
Q = "Compare 2026 pricing of Notion, Coda and Airtable"


def need_keys():
    s = get_settings()
    if not s.gemini_api_key.get_secret_value() or not s.tavily_api_key.get_secret_value():
        pytest.skip("live tests need GEMINI_API_KEY and TAVILY_API_KEY in .env")
    return s


@pytest.fixture(scope="module")
def lifecycle():
    s = need_keys()

    async def go():
        svc = RunService.create(s)
        lag, stop = [], asyncio.Event()

        async def ticker():  # stands in for /health: how long can the event loop be blocked during a run?
            loop, last = asyncio.get_running_loop(), asyncio.get_running_loop().time()
            while not stop.is_set():
                await asyncio.sleep(0.05)
                now = loop.time()
                lag.append(now - last - 0.05)
                last = now

        tick = asyncio.create_task(ticker())
        try:
            rid = await svc.submit(Q)
            async with svc.sm() as ses:
                first = (await ses.execute(text("SELECT status::text FROM research_runs WHERE id=:r"), {"r": rid})).scalar()
            events = [(seq, ev, d) async for seq, ev, d in svc.bus.subscribe(rid)]
            await svc.wait(rid)
        finally:
            stop.set()
            await tick
            await svc.aclose()
        return {"rid": str(rid), "first_status": first, "events": events, "max_lag": max(lag)}

    return asyncio.run(go())


def test_run_goes_queued_to_running_to_completed_with_totals_equal_to_the_ledger(lifecycle):
    rid = lifecycle["rid"]
    assert lifecycle["first_status"] in ("queued", "running")
    run = db("SELECT * FROM research_runs WHERE id=:r", r=rid)[0]
    assert run["status"] == "completed" and run["outcome"] in ("passed", "best_effort") and run["error_code"] is None
    assert run["started_at"] and run["completed_at"] and run["duration_ms"] > 0 and run["final_score"] is not None
    led = db("SELECT count(*) n, sum(prompt_tokens) pi, sum(completion_tokens) po, sum(cost_usd) c FROM llm_calls WHERE run_id=:r", r=rid)[0]
    assert led["n"] >= 6 and (run["total_input_tokens"], run["total_output_tokens"]) == (led["pi"], led["po"])
    assert float(run["total_cost_usd"]) == pytest.approx(float(led["c"]), abs=0.001)


def test_events_run_started_first_run_finished_last_agents_in_order_ids_consecutive(lifecycle):
    ev = lifecycle["events"]
    assert [s for s, _, _ in ev] == list(range(1, len(ev) + 1))
    assert ev[0][1] == "run_started" and ev[-1][1] == "run_finished" and ev[-1][2]["status"] == "completed"
    started = [d["agent"] for _, e, d in ev if e == "agent_started"]
    done = [d["agent"] for _, e, d in ev if e == "agent_completed"]
    assert started == done and started[:3] == ["retrieval", "verification", "synthesis"] and started[-1] == "finalize"
    assert any(e == "critique_result" for _, e, _ in ev)
    for (_, e1, d1), (_, e2, d2) in itertools.pairwise(ev):  # an agent completes before the next one starts
        if e1 == "agent_started" and e2 == "agent_completed":
            assert d1["agent"] == d2["agent"]


def test_every_artifact_of_the_run_is_persisted_and_the_citation_map_resolves(lifecycle):
    rid = lifecycle["rid"]
    for table, col in [("sources", "run_id"), ("source_chunks", "run_id"), ("claims", "run_id"),
                       ("report_revisions", "run_id"), ("critiques", "run_id"), ("reports", "run_id"),
                       ("agent_traces", "run_id"), ("run_events", "run_id"), ("llm_calls", "run_id")]:
        assert db(f"SELECT count(*) n FROM {table} WHERE {col}=:r", r=rid)[0]["n"] > 0, table
    assert db("SELECT count(*) n FROM claim_evidence e JOIN claims c ON c.id = e.claim_id WHERE c.run_id=:r", r=rid)[0]["n"] > 0
    cites = db("SELECT chunk_id FROM report_citations c JOIN report_revisions v ON v.id = c.revision_id WHERE v.run_id=:r", r=rid)
    ids = {str(x["id"]) for x in db("SELECT id FROM source_chunks WHERE run_id=:r", r=rid)}
    assert cites and {str(c["chunk_id"]) for c in cites} <= ids


def test_the_event_loop_is_never_blocked_for_long_during_a_run(lifecycle):
    """The /health requirement: embedding, FAISS and chunking run in threads. Allowed stall: 300 ms."""
    assert lifecycle["max_lag"] < 0.3, f"event loop blocked for {lifecycle['max_lag']:.2f}s"


def test_queue_limit_cancel_while_queued_and_cancel_while_running():
    s = need_keys().model_copy(update={"max_concurrent_runs": 1, "max_queued_runs": 1})

    async def go():
        svc = RunService.create(s)
        try:
            a = await svc.submit(Q)                  # takes the only slot
            await asyncio.sleep(0.5)
            b = await svc.submit(Q)                  # waits
            with pytest.raises(TooManyRuns):
                await svc.submit(Q)                  # queue (1) is full
            assert await svc.cancel(b)               # queued run closes without ever starting
            await svc.wait(b)
            assert await svc.cancel(a)               # running run stops at its next node
            await svc.wait(a)
            assert not await svc.cancel(a)           # already finished
            return str(a), str(b)
        finally:
            await svc.aclose()

    a, b = asyncio.run(go())
    rb = db("SELECT status::text s, outcome::text o, started_at FROM research_runs WHERE id=:r", r=b)[0]
    assert (rb["s"], rb["o"], rb["started_at"]) == ("cancelled", "cancelled", None)
    assert not db("SELECT 1 FROM agent_traces WHERE run_id=:r", r=b) and not db("SELECT 1 FROM llm_calls WHERE run_id=:r", r=b)
    ra = db("SELECT status::text s FROM research_runs WHERE id=:r", r=a)[0]["s"]
    assert ra == "cancelled" or ra == "completed"  # a very fast run may finish before the cancel lands
    assert [e["event"] for e in db("SELECT event FROM run_events WHERE run_id=:r ORDER BY seq", r=b)][-1] == "run_finished"
