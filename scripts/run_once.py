"""One real research run from the command line (Gemini, Tavily/SerpAPI, MiniLM, Postgres): no fakes.

  python -m scripts.run_once "your question" [competitor_brief|sales_call_prep|regulatory_summary]
Streams the run's events as they happen, then prints the report and the run's totals.
"""
import asyncio
import sys

from sqlalchemy import text

from services.run_service import RunService


def line(seq: int, event: str, d: dict) -> str:
    a = d.get("agent", "")
    extra = {"agent_completed": f"{d.get('duration_ms')} ms", "agent_progress": d.get("message", ""),
             "critique_result": f"score {d.get('overall_score')} gates {d.get('hard_gate_failures')} passed {d.get('passed')}",
             "run_finished": f"{d.get('status')}/{d.get('outcome')} score {d.get('final_score')}",
             "error": f"{d.get('code')}: {str(d.get('message'))[:120]}", "tool_call": f"{d.get('tool')} ok={d.get('ok')}"}.get(event, "")
    return f"{seq:>3} {event:<16} {a:<13} {extra}"


async def main(argv: list[str]) -> int:
    query = argv[0] if argv else "Compare 2026 pricing changes of Mixpanel, Amplitude and Heap"
    rtype = argv[1] if len(argv) > 1 else "competitor_brief"
    svc = RunService.create()
    try:
        rid = await svc.submit(query, rtype)
        print(f"run {rid} queued")
        async for seq, event, data in svc.bus.subscribe(rid):
            print(line(seq, event, data), flush=True)
        await svc.wait(rid)
        async with svc.sm() as s:
            run = (await s.execute(text("SELECT * FROM research_runs WHERE id = :r"), {"r": rid})).mappings().one()
            rep = (await s.execute(text("SELECT markdown FROM reports WHERE run_id = :r"), {"r": rid})).scalar()
            calls = (await s.execute(text("SELECT count(*) FROM llm_calls WHERE run_id = :r"), {"r": rid})).scalar()
        print(f"\nstatus={run['status']} outcome={run['outcome']} score={run['final_score']} iterations={run['iterations_used']} "
              f"duration={run['duration_ms']} ms tokens={run['total_input_tokens']}+{run['total_output_tokens']} "
              f"cost=${run['total_cost_usd']} llm_calls={calls} error={run['error_code']}")
        if rep:
            print("\n" + rep)
        return 0 if run["status"] == "completed" else 1
    finally:
        await svc.aclose()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
