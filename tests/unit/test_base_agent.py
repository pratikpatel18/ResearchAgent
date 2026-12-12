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
from services.llm_client import BudgetExceeded, LLMClient
from tests.unit.helpers import mk_settings


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class StubLLM:
    """Minimal ledger: lets the agent move cost/tokens so the trace delta can be checked."""

    spent_usd, tokens_in, tokens_out, budget_usd = 0.0, 0, 0, 1.0


def make_agent(sm, behaviour, llm=None, owned=frozenset({"x"})):
    from agents.base import Deps

    class A(BaseAgent):
        name = "retrieval"
        owned_keys = owned
        prompt_version = "9.9"

        async def execute(self, state, ctx):
            return await behaviour(self, state, ctx)

    return A(Deps(sm, llm or StubLLM(), Embedder(mk_settings(embedding_backend="hash")), mk_settings()))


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
    llm = StubLLM()

    async def ok(self, state, ctx):
        await ctx.progress("working")
        await ctx.tool_call("t", {"a": 1}, asyncio.sleep(0, "r"))
        llm.spent_usd, llm.tokens_in, llm.tokens_out = 0.25, 100, 50
        return {"x": [1, 2]}

    rid = await new_run(sm)
    out = await make_agent(sm, ok, llm).run({"run_id": str(rid), "query": "q query", "step_counter": 4})
    assert out == {"x": [1, 2], "step_counter": 5}
    (t,) = await trace_rows(sm, rid)
    assert (t.step_index, t.agent, t.status, t.prompt_version) == (5, "retrieval", "succeeded", "9.9")
    assert t.duration_ms is not None and t.duration_ms >= 0
    assert (t.tokens_in, t.tokens_out, float(t.cost_usd)) == (100, 50, 0.25)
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


async def test_budget_breach_raises_and_trace_failed(sm):
    from tests.unit.test_llm_client import ScriptBackend

    llm = LLMClient(mk_settings(), backend=ScriptBackend([("never", 1, 1)]), budget_usd=0.0)

    async def spend(self, state, ctx):
        await self.deps.llm.complete("p", purpose="decompose")
        return {}

    rid = await new_run(sm)
    with pytest.raises(BudgetExceeded):
        await make_agent(sm, spend, llm).run({"run_id": str(rid), "query": "q query"})
    assert (await trace_rows(sm, rid))[0].status == "failed"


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
