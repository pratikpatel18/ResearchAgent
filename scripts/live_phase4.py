"""Phase 4 live check: real Retrieval then Verification. Prints claims with status and evidence."""
import asyncio
import sys
import time

from agents.base import Deps
from agents.retrieval_agent import RetrievalAgent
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
    out = await VerificationAgent(deps).run(state)
    print(f"retrieval {t1 - t0:.0f}s, verification {time.monotonic() - t1:.0f}s, llm_calls={llm.calls}, tokens={llm.tokens_in}/{llm.tokens_out}")
    print("warnings:", out["warnings"])
    by: dict[str, int] = {}
    for c in out["claims"]:
        by[c["status"]] = by.get(c["status"], 0) + 1
    print("status counts:", by, "of", len(out["claims"]))
    for c in out["claims"]:
        print(f"\n{c['claim_ref']} [{c['status']} conf={c['confidence']} ind={c['independent_source_count']}] {c['text']}")
        print(f"    value={c['value']} {c['unit']} period={c['time_period']} group={str(c['conflict_group_id'])[:8]}")
        print("    evidence:", ", ".join(f"{e['chunk_ref']}:{e['stance'][:4]}" for e in c["evidence"]))
        print("    why:", c["rationale"][:200])


asyncio.run(main())
