"""Run Retrieval -> Verification -> Synthesis -> Critique by hand (no graph).

  python -m scripts.chain_agents                      # offline: fixture world, scripted LLM, no network
  python -m scripts.chain_agents --live "query" [report_type]   # real Gemini, Tavily/SerpAPI, MiniLM
"""
import asyncio
import sys
import time

from config import get_settings
from db.session import make_engine, make_sessionmaker
from services.embed_service import get_embedder
from services.llm_client import LLMClient
from tests.chain_world import run_chain
from tools.web_search import WebSearcher

sys.stdout.reconfigure(encoding="utf-8")


async def main(argv: list[str]) -> int:
    sm = make_sessionmaker(make_engine())
    t0 = time.monotonic()
    if argv and argv[0] == "--live":
        s = get_settings()
        query = argv[1] if len(argv) > 1 else "Compare 2026 pricing changes of Mixpanel, Amplitude and Heap"
        rtype = argv[2] if len(argv) > 2 else "competitor_brief"
        searcher = WebSearcher(s.tavily_api_key.get_secret_value(), s.serpapi_api_key.get_secret_value() if s.serpapi_api_key else None)
        state, _ = await run_chain(sm, LLMClient(s), searcher, get_embedder(), s, query, rtype)
    else:
        state, _ = await run_chain(sm)
    c = state["critiques"][-1]
    by: dict[str, int] = {}
    for x in state["claims"]:
        by[x["status"]] = by.get(x["status"], 0) + 1
    print(f"chain finished in {time.monotonic() - t0:.1f}s  claims={by}  warnings={[w['detail'] for w in state.get('warnings', [])]}")
    print(f"critique: overall={c['overall_score']} gates={c['hard_gate_failures']} passed={c['passed']} feedback={len(c['feedback'])}")
    for f in c["feedback"]:
        print(f"  [{f['severity']}] {f['section_key']}: {f['instruction'][:160]}")
    print("\n" + state["drafts"][-1]["markdown"])
    cites = {x for s in state["drafts"][-1]["report"]["sections"] for st in s["statements"] for x in st["citations"]}
    known = {ch["chunk_ref"] for ch in state["chunks"]}
    ok = bool(cites) and cites <= known and any(x["status"] == "verified" for x in state["claims"])
    print("CHAIN GATE:", "PASS" if ok else "FAIL", f"({len(cites)} distinct citations, all resolve: {cites <= known})")
    return 0 if ok else 1


raise SystemExit(asyncio.run(main(sys.argv[1:])))
