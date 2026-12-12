"""Phase 6 live check: real Gemini critique of (a) a clean golden draft and (b) a deliberately broken one."""
import asyncio
import json
import sys
from copy import deepcopy

from agents.base import Deps
from agents.critique_agent import CritiqueAgent
from config import get_settings
from db.session import make_engine, make_sessionmaker
from services import trace_service as ts
from services.embed_service import get_embedder
from services.llm_client import LLMClient
from tests.unit.test_critique_agent import SQ_INDEX, SUBQ, golden_chunks, load, seed
from tests.unit.test_synthesis_agent import claims

sys.stdout.reconfigure(encoding="utf-8")


async def critique(deps, sm, report, n):
    rid, chunks = await seed(sm, golden_chunks())
    cl = claims()
    for c in cl:
        c["sub_query_index"] = SQ_INDEX[c["claim_ref"]]
    async with sm() as s:
        rev = await ts.insert_revision(s, rid, n, report, "md", [])
        await s.commit()
    st = {"run_id": str(rid), "query": "Compare 2026 pricing", "report_type": "competitor_brief", "claims": cl,
          "chunks": chunks, "sub_queries": SUBQ, "drafts": [{"revision": n, "revision_id": str(rev), "report": report}]}
    return (await CritiqueAgent(deps).run(st))["critiques"][0]


async def main() -> int:
    s = get_settings()
    sm = make_sessionmaker(make_engine())
    deps = Deps(sm, LLMClient(s), get_embedder(), s)
    good = {**load("synthesize_2.json")["report"], "revision": 2}
    broken = deepcopy(good)
    broken["sections"][0]["statements"][0]["citations"] = ["S9-C9"]  # a citation that does not exist
    broken["sections"][2]["statements"][0]["citations"] = ["S1-C1"]  # a real chunk that is not evidence for the claim
    broken["confidence_notes"]["conflicts"] = []  # hidden conflict
    fails = []
    for name, rep, n in (("CLEAN golden draft 2", good, 2), ("BROKEN draft", broken, 2)):
        c = await critique(deps, sm, rep, n)
        print(f"\n=== {name}: overall={c['overall_score']} gates={c['hard_gate_failures']} passed={c['passed']}")
        print("scores:", json.dumps(c["scores"]))
        print("rationale:", c["rationale"][:300])
        for f in c["feedback"]:
            print(f"  [{f['severity']}] {f['section_key']}: {f['instruction'][:170]}")
        if name.startswith("CLEAN") and (c["hard_gate_failures"] or not c["passed"]):
            fails.append("clean draft did not pass")
        if name.startswith("BROKEN") and (c["passed"] or not {"HG2", "HG3", "HG6"} <= set(c["hard_gate_failures"])):
            fails.append("broken draft was not caught by HG2, HG3 and HG6")
    print("\nPHASE 6 LIVE CHECK:", "PASS" if not fails else f"FAIL {fails}")
    return 1 if fails else 0


raise SystemExit(asyncio.run(main()))
