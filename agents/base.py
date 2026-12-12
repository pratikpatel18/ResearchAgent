"""BaseAgent: trace row, cancel check, events, cost snapshot, owned-keys rule. Agents never call each other."""
import time
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from config import Settings
from services import trace_service as ts
from services.embed_service import Embedder


class StopRun(Exception):
    """Cancel flag seen at node entry."""


class AgentError(Exception):
    """A typed, run-level failure (code becomes research_runs.error_code)."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


@dataclass
class Deps:
    sessionmaker: async_sessionmaker[AsyncSession]
    llm: Any  # LLMClient or FakeLLM
    embedder: Embedder
    settings: Settings
    searcher: Any = None  # WebSearcher
    faiss: Any = None  # FaissRetriever
    events: Any = None  # EventBus (publishes and persists); when None events are only persisted


@dataclass
class Ctx:
    """Per-invocation context (agent instances are shared across concurrent runs, so no state on `self`)."""

    deps: Deps
    run_id: uuid.UUID
    trace_id: int
    step_index: int
    agent: str
    iteration: int
    tool_calls: list[dict[str, Any]] = field(default_factory=list)

    async def emit(self, event: str, data: dict[str, Any]) -> None:
        if self.deps.events is not None:
            await self.deps.events.publish(self.run_id, event, data)
            return
        async with self.deps.sessionmaker() as s:
            await ts.insert_event(s, self.run_id, event, data)

    async def progress(self, message: str, **detail: Any) -> None:
        await self.emit("agent_progress", {"step_index": self.step_index, "agent": self.agent,
                                           "message": message, "detail": detail})

    async def tool_call(self, tool: str, args: dict[str, Any], aw: Awaitable[Any]) -> Any:
        """Await a tool, record timing in the trace and emit a tool_call event."""
        t0, ok = time.monotonic(), True
        try:
            return await aw
        except Exception:
            ok = False
            raise
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            self.tool_calls.append({"tool": tool, "args": args, "duration_ms": ms, "ok": ok})
            await self.emit("tool_call", {"agent": self.agent, "tool": tool, "args_summary": args,
                                          "ok": ok, "duration_ms": ms})


class BaseAgent:
    name: str = ""
    owned_keys: frozenset[str] = frozenset()
    prompt_version: str | None = None
    check_cancel: bool = True  # Finalize must still run (and record the end) after a cancel

    def __init__(self, deps: Deps):
        self.deps = deps

    async def execute(self, state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        raise NotImplementedError

    def summarize(self, out: dict[str, Any]) -> dict[str, Any]:
        return {k: len(v) if isinstance(v, (list, dict)) else v for k, v in out.items()}

    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        """LangGraph node entry point."""
        d = self.deps
        run_id = uuid.UUID(str(state["run_id"]))
        iteration = int(state.get("iteration", 0))
        step = int(state.get("step_counter", 0)) + 1
        async with d.sessionmaker() as s:
            if self.check_cancel and await ts.is_cancel_requested(s, run_id):
                raise StopRun(f"run {run_id} cancelled")
            trace_id = await ts.open_trace(s, run_id, step, self.name, iteration, self.prompt_version,
                                           {"query": state.get("query"), "iteration": iteration})
        ctx = Ctx(d, run_id, trace_id, step, self.name, iteration)
        await ctx.emit("agent_started", {"step_index": step, "agent": self.name, "iteration": iteration})
        llm = d.llm
        before = (getattr(llm, "spent_usd", 0.0), getattr(llm, "tokens_in", 0), getattr(llm, "tokens_out", 0))
        try:
            out = await self.execute(state, ctx)
            extra = set(out) - self.owned_keys
            if extra:
                raise AgentError("CONTRACT_VIOLATION", f"{self.name} returned keys it does not own: {sorted(extra)}")
        except Exception as e:
            await self._close(ctx, "failed", {}, before, error=f"{type(e).__name__}: {e}"[:500])
            raise
        ms = await self._close(ctx, "succeeded", self.summarize(out), before)
        await ctx.emit("agent_completed", {"step_index": step, "agent": self.name, "iteration": iteration,
                                           "duration_ms": ms, "output_summary": self.summarize(out)})
        return {**out, "step_counter": step}

    async def _close(self, ctx: Ctx, status: str, summary: dict[str, Any], before: tuple[float, int, int],
                     error: str | None = None) -> int:
        llm = self.deps.llm
        async with self.deps.sessionmaker() as s:
            return await ts.close_trace(
                s, ctx.trace_id, status, summary, ctx.tool_calls,
                getattr(llm, "tokens_in", 0) - before[1], getattr(llm, "tokens_out", 0) - before[2],
                getattr(llm, "spent_usd", 0.0) - before[0], error)
