"""Phase 3 live check: one real Retrieval run (real LLM, Tavily, MiniLM embeddings). Prints what it found."""
import asyncio
import sys
import time

from agents.base import Deps
from agents.retrieval_agent import RetrievalAgent
from config import get_settings
from db.session import make_engine, make_sessionmaker
from services import trace_service as ts
from services.embed_service import get_embedder
from services.llm_client import LLMClient
from tools.web_search import WebSearcher

sys.stdout.reconfigure(encoding="utf-8")
QUERY = sys.argv[1] if len(sys.argv) > 1 else "Compare 2026 pricing changes of Mixpanel, Amplitude and Heap"


async def main() -> None:
    s = get_settings()
    sm = make_sessionmaker(make_engine())
    llm = LLMClient(s)
    searcher = WebSearcher(s.tavily_api_key.get_secret_value(), s.serpapi_api_key.get_secret_value() if s.serpapi_api_key else None)
    async with sm() as ses:
        rid = await ts.create_run(ses, QUERY)
    t0 = time.monotonic()
    out = await RetrievalAgent(Deps(sm, llm, get_embedder(), s, searcher)).run({"run_id": str(rid), "query": QUERY, "report_type": "competitor_brief"})
    print(f"run {rid}  {time.monotonic() - t0:.1f}s  llm_calls={llm.calls} tokens={llm.tokens_in}/{llm.tokens_out} cost=${llm.spent_usd:.4f}")
    print("sub_queries:", out["sub_queries"])
    print("warnings:", out["warnings"])
    for i, q in enumerate(out["sub_queries"]):
        cs = [c for c in out["chunks"] if c["sub_query_index"] == i]
        print(f"\n[{i}] {q}  -> {len(cs)} chunks from {len({c['domain'] for c in cs})} domains")
        for c in cs:
            print(f"  {c['chunk_ref']:7} {c['retrieval_score']:.2f} {c['domain']:26} {c['text'][:110]!r}")


asyncio.run(main())
