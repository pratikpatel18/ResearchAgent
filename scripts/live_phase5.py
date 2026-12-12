"""Phase 5 live check: real Retrieval, Verification, Synthesis. Prints the report."""
import asyncio
import sys
import time

from agents.base import Deps
from agents.retrieval_agent import RetrievalAgent
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import VerificationAgent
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
    deps = Deps(sm, llm, get_embedder(), s, searcher)
    async with sm() as ses:
        rid = await ts.create_run(ses, QUERY)
    state = {"run_id": str(rid), "query": QUERY, "report_type": "competitor_brief"}
    t0 = time.monotonic()
    state.update(await RetrievalAgent(deps).run(state))
    t1 = time.monotonic()
    state.update(await VerificationAgent(deps).run(state))
    t2 = time.monotonic()
    out = await SynthesisAgent(deps).run(state)
    print(f"retrieval {t1 - t0:.0f}s, verification {t2 - t1:.0f}s, synthesis {time.monotonic() - t2:.0f}s, llm_calls={llm.calls}")
    by: dict[str, int] = {}
    for c in state["claims"]:
        by[c["status"]] = by.get(c["status"], 0) + 1
    print("claims:", by)
    print("synthesis fixes:", [w["detail"] for w in out["warnings"]])
    print("=" * 80)
    print(out["drafts"][0]["markdown"])


asyncio.run(main())
