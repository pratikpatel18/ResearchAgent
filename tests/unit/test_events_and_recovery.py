"""EventBus and orphan recovery against the real Postgres (no LLM, no search)."""
import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from config import get_settings
from services import trace_service as ts
from services.embed_service import Embedder
from services.events import EventBus
from services.run_service import RunService
from tests.unit.helpers import mk_settings


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def new_run(sm, status="queued"):
    async with sm() as s:
        rid = await ts.create_run(s, "event bus test query")
        if status != "queued":
            await ts.update_run_status(s, rid, status, "passed" if status == "completed" else None)
    return rid


async def collect(bus, rid, after=0):
    return [(seq, ev) async for seq, ev, _ in bus.subscribe(rid, after)]


async def test_replay_in_order_ends_at_run_finished_and_honours_last_event_id(sm):
    bus, rid = EventBus(sm), await new_run(sm)
    for ev in ("run_started", "agent_started", "agent_completed", "run_finished"):
        await bus.publish(rid, ev, {})
    got = await collect(bus, rid)
    assert [e for _, e in got] == ["run_started", "agent_started", "agent_completed", "run_finished"]
    assert [s for s, _ in got] == [1, 2, 3, 4]
    assert [s for s, _ in await collect(bus, rid, after=2)] == [3, 4]  # Last-Event-ID


async def test_live_subscriber_gets_concurrent_events_in_seq_order_and_nothing_twice(sm):
    bus, rid = EventBus(sm), await new_run(sm)
    await bus.publish(rid, "run_started", {})
    sub = asyncio.create_task(collect(bus, rid))
    await asyncio.sleep(0.1)  # subscriber is now waiting on the live queue
    await asyncio.gather(*(bus.publish(rid, "agent_progress", {"i": i}) for i in range(12)))  # parallel emitters
    await bus.publish(rid, "run_finished", {})
    got = await asyncio.wait_for(sub, 10)
    assert [s for s, _ in got] == list(range(1, 15)) and got[-1][1] == "run_finished"
    assert not bus._subs  # the subscriber unregistered itself


async def test_orphaned_runs_become_failed_interrupted_and_finished_runs_are_untouched(sm):
    running, queued, done = await new_run(sm, "running"), await new_run(sm), await new_run(sm, "completed")
    async with sm() as s:
        await ts.open_trace(s, running, 1, "retrieval", 0, None, {})
    s_ = mk_settings(embedding_backend="hash")
    svc = RunService(sm, s_, Embedder(s_), None)
    assert await svc.recover_orphans() >= 2
    async with sm() as s:
        rows = {r["id"]: r for r in (await s.execute(text(
            "SELECT id, status::text st, outcome::text oc, error_code FROM research_runs WHERE id = ANY(:i)"),
            {"i": [running, queued, done]})).mappings().all()}
        tr = (await s.execute(text("SELECT status::text FROM agent_traces WHERE run_id = :r"), {"r": running})).scalar()
    for rid in (running, queued):
        assert (rows[rid]["st"], rows[rid]["oc"], rows[rid]["error_code"]) == ("failed", "failed", "INTERRUPTED")
        evs = await collect(svc.bus, rid)
        assert [e for _, e in evs][-2:] == ["error", "run_finished"]
    assert (rows[done]["st"], rows[done]["error_code"]) == ("completed", None) and tr == "failed"


async def test_cancel_stops_a_run_stuck_in_one_long_agent_after_the_grace_period(sm, monkeypatch):
    """Live 2026-12-15: a run cancelled during Verification kept going for 10+ minutes (cancel is checked only between
    agents). A long sleep stands in for that agent; the run must end cancelled soon after the grace period."""
    import services.run_service as rs

    async def one_long_agent(deps, state):
        async with sm() as s:
            await ts.update_run_status(s, state["run_id"], "running", None)
        await asyncio.sleep(600)

    monkeypatch.setattr(rs, "run_workflow", one_long_agent)
    s_ = mk_settings(embedding_backend="hash")
    svc = RunService(sm, s_, Embedder(s_), None)
    svc.cancel_grace_s = 0.5
    rid = await svc.submit("cancel grace test query")
    for _ in range(100):
        if rid in svc._started:
            break
        await asyncio.sleep(0.05)
    assert await svc.cancel(rid)
    await asyncio.wait_for(svc.wait(rid), timeout=15)
    async with sm() as s:
        row = (await s.execute(text("SELECT status::text st, outcome::text oc, error_code FROM research_runs WHERE id = :r"),
                               {"r": rid})).mappings().one()
    assert (row["st"], row["oc"], row["error_code"]) == ("cancelled", "cancelled", None)
    assert not await svc.cancel(rid)  # a finished run: the API turns this into 409
