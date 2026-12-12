"""Run the whole LangGraph workflow for real (Gemini, Tavily/SerpAPI, MiniLM, Postgres): no fakes.

  python -m scripts.run_graph "query" [report_type]
"""
import asyncio
import sys
import time
from typing import Any

from sqlalchemy import text

from agents.base import Deps
from config import Settings, get_settings
from db.session import make_engine, make_sessionmaker
from graph.workflow import initial_state, run_workflow
from services import trace_service as ts
from services.embed_service import get_embedder
from services.llm_client import LLMClient, make_db_recorder
from tools.web_search import WebSearcher


async def run_graph(query: str, report_type: str = "competitor_brief", settings: Settings | None = None,
                    cancel_first: bool = False) -> tuple[dict[str, Any], LLMClient, Any]:
    s = settings or get_settings()
    engine = make_engine()
    sm = make_sessionmaker(engine)
    try:
        async with sm() as ses:
            rid = await ts.create_run(ses, query, report_type, max_iterations=s.max_revisions)
            if cancel_first:
                await ses.execute(text("UPDATE research_runs SET cancel_requested = TRUE WHERE id = :r"), {"r": rid})
                await ses.commit()
        llm = LLMClient(s, recorder=make_db_recorder(sm, rid))
        searcher = WebSearcher(s.tavily_api_key.get_secret_value(),
                               s.serpapi_api_key.get_secret_value() if s.serpapi_api_key else None)
        deps = Deps(sm, llm, get_embedder(), s, searcher)
        state = await run_workflow(deps, initial_state(deps, rid, query, report_type, s.max_revisions))
        return state, llm, rid
    finally:
        await engine.dispose()


async def main(argv: list[str]) -> int:
    query = argv[0] if argv else "Compare 2026 pricing changes of Mixpanel, Amplitude and Heap"
    t0 = time.monotonic()
    state, llm, rid = await run_graph(query, argv[1] if len(argv) > 1 else "competitor_brief")
    print(f"run {rid} finished in {time.monotonic() - t0:.0f}s  outcome={state.get('outcome')}  revisions={len(state.get('drafts', []))}"
          f"  scores={[c['overall_score'] for c in state.get('critiques', [])]}  llm_calls={llm.calls}")
    print(f"error={state.get('error')}  warnings={len(state.get('warnings', []))}")
    if state.get("final_report"):
        print(f"final revision: {state['final_revision']}\n")
        d = next(d for d in state["drafts"] if d["revision"] == state["final_revision"])
        print(d["markdown"])
    return 0 if state.get("outcome") in ("passed", "best_effort") else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
