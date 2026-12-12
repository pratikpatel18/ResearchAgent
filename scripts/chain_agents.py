"""Run Retrieval -> Verification -> Synthesis -> Critique by hand (no graph), for real: Gemini, Tavily/SerpAPI, MiniLM.

  python -m scripts.chain_agents "query" [report_type]
No fake LLM, no fake search results (project rule). Needs the dev Postgres and valid keys in .env.
"""
import asyncio
import sys
import time
import uuid
from typing import Any

from agents.base import Deps
from agents.critique_agent import CritiqueAgent
from agents.retrieval_agent import RetrievalAgent
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import VerificationAgent
from config import get_settings
from db.session import make_engine, make_sessionmaker
from services import trace_service as ts
from services.embed_service import get_embedder
from services.llm_client import LLMClient, make_db_recorder
from tools.web_search import WebSearcher

APPEND = {"drafts", "critiques", "warnings"}  # the graph's append-reducer keys (Phase 8 replaces merge())


def merge(state: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    new = dict(state)
    for k, v in out.items():
        new[k] = new.get(k, []) + v if k in APPEND else v
    return new


async def run_chain(query: str, report_type: str = "competitor_brief") -> tuple[dict[str, Any], LLMClient, uuid.UUID]:
    s = get_settings()
    engine = make_engine()
    sm = make_sessionmaker(engine)
    try:
        async with sm() as ses:
            rid = await ts.create_run(ses, query, report_type)
        llm = LLMClient(s, recorder=make_db_recorder(sm, rid))
        searcher = WebSearcher(s.tavily_api_key.get_secret_value(),
                               s.serpapi_api_key.get_secret_value() if s.serpapi_api_key else None)
        deps = Deps(sm, llm, get_embedder(), s, searcher)
        state: dict[str, Any] = {"run_id": str(rid), "query": query, "report_type": report_type}
        for agent in (RetrievalAgent(deps), VerificationAgent(deps), SynthesisAgent(deps), CritiqueAgent(deps)):
            state = merge(state, await agent.run(state))
        return state, llm, rid
    finally:
        await engine.dispose()


async def main(argv: list[str]) -> int:
    query = argv[0] if argv else "Compare 2026 pricing changes of Mixpanel, Amplitude and Heap"
    t0 = time.monotonic()
    state, llm, _ = await run_chain(query, argv[1] if len(argv) > 1 else "competitor_brief")
    c = state["critiques"][-1]
    by: dict[str, int] = {}
    for x in state["claims"]:
        by[x["status"]] = by.get(x["status"], 0) + 1
    print(f"chain finished in {time.monotonic() - t0:.0f}s  llm_calls={llm.calls}  claims={by}")
    print(f"warnings: {[w['detail'] for w in state.get('warnings', [])]}")
    print(f"critique: overall={c['overall_score']} gates={c['hard_gate_failures']} passed={c['passed']} feedback={len(c['feedback'])}")
    for f in c["feedback"]:
        print(f"  [{f['severity']}] {f['section_key']}: {f['instruction'][:160]}")
    print("\n" + state["drafts"][-1]["markdown"])
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
