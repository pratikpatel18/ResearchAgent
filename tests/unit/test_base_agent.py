import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from agents.base import AgentError, BaseAgent, StopRun
from config import get_settings
from services import trace_service as ts
from services.embed_service import Embedder
from services.llm_client import LLMClient
from tests.unit.helpers import mk_settings


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def make_agent(sm, behaviour, llm=None, owned=frozenset({"x"})):
    from agents.base import Deps

    class A(BaseAgent):
        name = "retrieval"
        owned_keys = owned
        prompt_version = "9.9"

        async def execute(self, state, ctx):
            return await behaviour(self, state, ctx)

    return A(Deps(sm, llm or LLMClient(mk_settings()), Embedder(mk_settings(embedding_backend="hash")), mk_settings()))


async def new_run(sm):
    async with sm() as s:
        return await ts.create_run(s, "base agent test query")


async def trace_rows(sm, rid):
    async with sm() as s:
        return (await s.execute(text(
            "SELECT step_index, agent, status, prompt_version, duration_ms, error, tokens_in, tokens_out, cost_usd, "
            "tool_calls FROM agent_traces WHERE run_id=:r ORDER BY step_index"), {"r": rid})).mappings().all()


async def events(sm, rid):
    async with sm() as s:
        return [r[0] for r in (await s.execute(text("SELECT event FROM run_events WHERE run_id=:r ORDER BY seq"),
                                               {"r": rid})).all()]


async def test_success_trace_events_and_owned_keys(sm):
    async def ok(self, state, ctx):
        await ctx.progress("working")
        await ctx.tool_call("t", {"a": 1}, asyncio.sleep(0, "r"))
        return {"x": [1, 2]}

    rid = await new_run(sm)
    out = await make_agent(sm, ok).run({"run_id": str(rid), "query": "q query", "step_counter": 4})
    assert out == {"x": [1, 2], "step_counter": 5}
    (t,) = await trace_rows(sm, rid)
    assert (t.step_index, t.agent, t.status, t.prompt_version) == (5, "retrieval", "succeeded", "9.9")
    assert t.duration_ms is not None and t.duration_ms >= 0
    assert (t.tokens_in, t.tokens_out, float(t.cost_usd)) == (0, 0, 0)  # no LLM call was made
    assert t.tool_calls[0]["tool"] == "t" and t.tool_calls[0]["ok"] is True
    assert await events(sm, rid) == ["agent_started", "agent_progress", "tool_call", "agent_completed"]


async def test_failure_closes_trace_failed_and_reraises(sm):
    async def boom(self, state, ctx):
        raise RuntimeError("kaput")

    rid = await new_run(sm)
    with pytest.raises(RuntimeError):
        await make_agent(sm, boom).run({"run_id": str(rid), "query": "q query"})
    (t,) = await trace_rows(sm, rid)
    assert t.status == "failed" and "kaput" in t.error and t.duration_ms is not None


async def test_cancel_flag_raises_stop_run_before_any_work(sm):
    called = []

    async def never(self, state, ctx):
        called.append(1)
        return {}

    rid = await new_run(sm)
    async with sm() as s:
        await s.execute(text("UPDATE research_runs SET cancel_requested = TRUE WHERE id=:r"), {"r": rid})
        await s.commit()
    with pytest.raises(StopRun):
        await make_agent(sm, never).run({"run_id": str(rid), "query": "q query"})
    assert not called and await trace_rows(sm, rid) == []


async def test_returning_unowned_key_is_a_contract_violation(sm):
    async def bad(self, state, ctx):
        return {"x": 1, "claims": []}

    rid = await new_run(sm)
    with pytest.raises(AgentError) as e:
        await make_agent(sm, bad).run({"run_id": str(rid), "query": "q query"})
    assert e.value.code == "CONTRACT_VIOLATION" and "claims" in e.value.message
    assert (await trace_rows(sm, rid))[0].status == "failed"


async def test_concurrent_events_get_unique_consecutive_seq(sm):
    rid = await new_run(sm)

    async def one(i):
        async with sm() as s:
            return await ts.insert_event(s, rid, "agent_progress", {"i": i})

    seqs = await asyncio.gather(*(one(i) for i in range(20)))
    assert sorted(seqs) == list(range(1, 21))


def test_uuid_state_run_id_accepts_str():
    assert uuid.UUID(str(uuid.uuid4()))


async def test_a_node_that_fails_after_a_cancel_request_ends_cancelled_not_failed(sm):
    from graph.workflow import make_node

    async def fail_after_cancel(self, state, ctx):
        async with sm() as s:
            await s.execute(text("UPDATE research_runs SET cancel_requested = TRUE WHERE id = :r"), {"r": ctx.run_id})
            await s.commit()
        raise AgentError("LLM_FAILURE", "daily cap reached")  # what happened live: cancel during a long agent, then an error

    async def fail(self, state, ctx):
        raise AgentError("LLM_FAILURE", "daily cap reached")

    rid = await new_run(sm)
    out = await make_node(make_agent(sm, fail_after_cancel))({"run_id": str(rid), "step_counter": 0})
    assert out.get("cancelled") is True and "error" not in out and out["step_counter"] == 1
    rid2 = await new_run(sm)  # no cancel request: the error stands
    out2 = await make_node(make_agent(sm, fail))({"run_id": str(rid2), "step_counter": 0})
    assert out2["error"]["code"] == "LLM_FAILURE" and not out2.get("cancelled")


async def test_a_revision_publishes_revision_requested_and_each_warning_as_an_sse_event(sm):
    from graph.workflow import make_node
    from services.events import EventBus

    async def write_revision(self, state, ctx):
        return {"warnings": [{"code": "synthesis_fix", "detail": "dropped an uncited number"}]}

    agent = make_agent(sm, write_revision, owned=frozenset({"warnings"}))
    agent.name = "synthesis"
    agent.deps.events = EventBus(sm)
    rid = await new_run(sm)
    crit = {"iteration": 1, "overall_score": 0.62, "passed": False, "hard_gate_failures": ["HG1"], "pass_threshold": 0.75,
            "feedback": [{"instruction": "a"}, {"instruction": "b"}]}
    state = {"run_id": str(rid), "step_counter": 2, "iteration": 1, "drafts": [{"revision": 1}],
             "critiques": [crit], "feedback": crit["feedback"]}
    await make_node(agent)(state)
    async with sm() as s:
        evs = (await s.execute(text("SELECT event, data FROM run_events WHERE run_id = :r ORDER BY seq"), {"r": rid})).all()
    named = {e: d for e, d in evs}
    assert named["revision_requested"] == {"iteration": 2, "reason": "hard gates failed: HG1", "feedback_items": 2}
    assert named["warning"] == {"code": "synthesis_fix", "detail": "dropped an uncited number"}
    assert [e for e, _ in evs].index("revision_requested") < [e for e, _ in evs].index("agent_started")

    rid2 = await new_run(sm)  # a first draft is not a revision
    await make_node(agent)({"run_id": str(rid2), "step_counter": 0, "iteration": 0})
    async with sm() as s:
        assert "revision_requested" not in (await s.execute(
            text("SELECT array_agg(event::text) FROM run_events WHERE run_id = :r"), {"r": rid2})).scalar()
