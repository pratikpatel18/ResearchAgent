"""Phase 2 live check: real Tavily search + real Gemini structured output through our client."""
import asyncio

from config import get_settings
from schemas.llm_schema import DecomposeOutput, ExtractionOutput
from schemas.report_schema import SynthesisOutput
from services.llm_client import LLMClient
from tools.web_search import WebSearcher


async def main() -> None:
    s = get_settings()
    ws = WebSearcher(s.tavily_api_key.get_secret_value(), s.serpapi_api_key.get_secret_value() if s.serpapi_api_key else None)
    out = await ws.search("SaaS analytics pricing changes 2026", max_results=4)
    print(f"search: provider={out.provider} results={len(out.results)} warnings={out.warnings}")
    for r in out.results:
        print(f"  {r.domain:28} len={len(r.content):6}  {r.title[:60]}")

    llm = LLMClient(s)
    d = await llm.complete_json(DecomposeOutput, "Split into at most 3 search queries (one per company): "
                                "Compare 2026 pricing changes of Acme Analytics, Brightlytics and Chartwell. "
                                'Return {"sub_queries": [...]}', purpose="decompose", tier="fast", temperature=0)
    print("decompose:", d.sub_queries)
    e = await llm.complete_json(ExtractionOutput, 'Extract atomic claims from chunk S1-C1: "Acme Pro costs $59 per '
                                'month, effective March 2026." Use chunk_ref S1-C1.', purpose="extract_claims",
                                tier="fast", temperature=0)
    print("extract:", e.claims[0].model_dump() if e.claims else None)
    # hardest schema we will send (nested, Optional, validators): just check the API accepts it
    try:
        await llm.complete_json(SynthesisOutput, "Write a tiny valid report about Acme Pro plan costing $59/month "
                                "citing S1-C1 and claim K1 (verified). Fill every required field.",
                                purpose="synthesize", temperature=0)
        print("synthesis schema: OK (valid SynthesisOutput)")
    except Exception as ex:  # noqa: BLE001
        print("synthesis schema: FAIL", type(ex).__name__, str(ex)[:300])
    print(f"calls={llm.calls}")


asyncio.run(main())
