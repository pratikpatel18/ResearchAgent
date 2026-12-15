"""Run lifecycle: submit (queued) -> execute in a background task (running) -> completed/failed/cancelled.
Up to MAX_CONCURRENT_RUNS execute at once and MAX_QUEUED_RUNS wait; beyond that submit raises TooManyRuns (API: 429)."""
import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from agents.base import Deps
from config import Settings, get_settings
from db.session import make_engine, make_sessionmaker
from graph.workflow import initial_state, run_workflow
from schemas.api_schema import ResearchOptions
from services import trace_service as ts
from services.embed_service import Embedder, get_embedder, token_counter
from services.events import EventBus
from services.llm_client import LLMClient, make_db_recorder
from services.logging_setup import run_id_var
from tools.web_search import WebSearcher

log = logging.getLogger(__name__)


class TooManyRuns(Exception):
    pass


class RunService:
    def __init__(self, sm: async_sessionmaker[Any], settings: Settings, embedder: Embedder, searcher: Any,
                 bus: EventBus | None = None, faiss: Any = None, engine: AsyncEngine | None = None):
        self.sm, self.settings, self.embedder, self.searcher, self.faiss = sm, settings, embedder, searcher, faiss
        self.bus = bus or EventBus(sm)
        self._engine = engine
        self._sem = asyncio.Semaphore(settings.max_concurrent_runs)
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._started: set[uuid.UUID] = set()
        # a running run stops at the next agent boundary; one agent can take 10+ minutes on a slow provider, so after
        # this many seconds its task is cancelled outright. shortcut: fixed, not a setting; make it one if it needs tuning
        self.cancel_grace_s = 30.0

    @classmethod
    def create(cls, settings: Settings | None = None) -> "RunService":
        s = settings or get_settings()
        engine = make_engine()
        searcher = WebSearcher(s.tavily_api_key.get_secret_value(),
                               s.serpapi_api_key.get_secret_value() if s.serpapi_api_key else None)
        svc = cls(make_sessionmaker(engine), s, get_embedder(), searcher, engine=engine)
        svc.warm()
        return svc

    def warm(self) -> None:
        """Load the embedding model and tokenizer now (startup), so the first run never blocks the event loop."""
        token_counter(self.settings.embedding_backend, self.settings.embedding_model)
        self.embedder.embed(["warm up"])

    async def aclose(self) -> None:
        for t in list(self._tasks.values()):
            t.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        if self._engine:
            await self._engine.dispose()

    # ---- lifecycle
    async def submit(self, query: str, report_type: str = "competitor_brief",
                     options: ResearchOptions | dict[str, Any] | None = None, *, api_key_id: uuid.UUID | None = None,
                     idempotency_key: str | None = None, request_hash: str | None = None,
                     metadata: dict[str, Any] | None = None) -> uuid.UUID:
        o = options if isinstance(options, ResearchOptions) else ResearchOptions(**(options or {}))
        if len(self._tasks) - len(self._started) >= self.settings.max_queued_runs:
            raise TooManyRuns(f"{self.settings.max_queued_runs} runs are already waiting")
        async with self.sm() as s:
            rid = await ts.create_run(s, query, report_type, config=o.model_dump(), max_iterations=o.max_iterations,
                                      api_key_id=api_key_id, idempotency_key=idempotency_key,
                                      request_hash=request_hash, metadata=metadata)
        task = asyncio.create_task(self._execute(rid, query, report_type, o))
        self._tasks[rid] = task
        task.add_done_callback(lambda _t: self._tasks.pop(rid, None))
        return rid

    async def wait(self, rid: uuid.UUID) -> None:
        if task := self._tasks.get(rid):
            await asyncio.shield(task)

    async def cancel(self, rid: uuid.UUID) -> bool:
        """Ask a queued or running run to stop. False if it is unknown or already finished."""
        async with self.sm() as s:
            r = await s.execute(text("UPDATE research_runs SET cancel_requested = TRUE WHERE id = :r "
                                     "AND status IN ('queued','running') RETURNING id"), {"r": rid})
            await s.commit()
            if r.first() is None:
                return False
        if (t := self._tasks.get(rid)) and rid not in self._started:
            t.cancel()  # still waiting for a slot: close it without starting
        elif t:
            asyncio.get_running_loop().call_later(self.cancel_grace_s, lambda: t.done() or t.cancel())
        return True

    async def recover_orphans(self) -> int:
        """At startup: runs left queued/running by a dead process become failed/INTERRUPTED."""
        async with self.sm() as s:
            ids = [r[0] for r in (await s.execute(text(
                "UPDATE research_runs SET status = 'failed', outcome = 'failed', error_code = 'INTERRUPTED', "
                "error_message = 'the server stopped while this run was in progress', completed_at = now() "
                "WHERE status IN ('queued','running') RETURNING id"))).all()]
            await s.execute(text("UPDATE agent_traces SET status = 'failed', error = 'interrupted', ended_at = now() "
                                 "WHERE status = 'running' AND run_id = ANY(:ids)"), {"ids": ids})
            await s.commit()
        for rid in ids:
            await self._announce(rid)
        return len(ids)

    # ---- internals
    def _effective(self, o: ResearchOptions) -> Settings:
        return self.settings.model_copy(update={
            "max_revisions": o.max_iterations, "critique_pass_threshold": o.pass_threshold,
            "run_max_cost_usd": min(o.max_cost_usd, self.settings.run_max_cost_usd)})

    async def _execute(self, rid: uuid.UUID, query: str, rtype: str, o: ResearchOptions) -> None:
        run_id_var.set(str(rid))  # this task's own context: every log line of the run carries its id
        try:
            async with self._sem:
                self._started.add(rid)
                log.info("run started (%s)", rtype)
                await self.bus.publish(rid, "run_started", {"run_id": str(rid), "query": query, "config": o.model_dump()})
                st = self._effective(o)
                llm = await asyncio.to_thread(LLMClient, st, recorder=make_db_recorder(self.sm, rid))  # ~0.6 s to build
                deps = Deps(self.sm, llm, self.embedder, st, self.searcher, self.faiss, self.bus)
                await run_workflow(deps, initial_state(deps, rid, query, rtype, o.max_iterations, o.model_dump()))
        except asyncio.CancelledError:  # cancelled while queued, stopped after a cancel request, or shutting down
            if rid in self._started and await self._cancel_requested(rid):
                await self._close(rid, "cancelled", "cancelled", None, "cancelled by the caller")
            elif rid in self._started:
                await self._close(rid, "failed", "failed", "INTERRUPTED", "the server stopped during this run")
            else:
                await self._close(rid, "cancelled", "cancelled", None, "cancelled before it started")
        except Exception as e:  # noqa: BLE001 - whatever happens, the run must end in a terminal state
            await self._close(rid, "failed", "failed", "INTERNAL_ERROR", f"{type(e).__name__}: {e}"[:500])
        finally:
            self._started.discard(rid)
        await self._announce(rid)

    async def _cancel_requested(self, rid: uuid.UUID) -> bool:
        async with self.sm() as s:
            return await ts.is_cancel_requested(s, rid)

    async def _close(self, rid: uuid.UUID, status: str, outcome: str, code: str | None, msg: str) -> None:
        async with self.sm() as s:
            await ts.close_dangling_traces(s, rid, "interrupted before it finished")
            await ts.finish_run(s, rid, status, outcome, error_code=code, error_message=msg, final_score=None,
                                passed=None, iterations=0, warnings=[], tokens_in=0, tokens_out=0, cost_usd=0.0)

    async def _announce(self, rid: uuid.UUID) -> None:
        async with self.sm() as s:
            run = await ts.get_run(s, rid)
        if not run:
            return
        log.info("run finished: %s/%s %s", run["status"], run["outcome"], run["error_code"] or "")
        if run["error_code"]:
            await self.bus.publish(rid, "error", {"code": run["error_code"], "message": run["error_message"]})
        await self.bus.publish(rid, "run_finished", {
            "status": run["status"], "outcome": run["outcome"],
            "final_score": float(run["final_score"]) if run["final_score"] is not None else None,
            "duration_ms": run["duration_ms"],
            "links": {"run": f"/research/{rid}", "report": f"/research/{rid}/report", "trace": f"/research/{rid}/trace"}})
