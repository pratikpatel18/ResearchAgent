"""The LangGraph workflow: retrieval -> verification -> synthesis -> critique -(fail)-> synthesis, else finalize."""
import asyncio
import uuid
from typing import Any

from langgraph.graph import END, START, StateGraph

from agents.base import AgentError, BaseAgent, Deps, StopRun
from agents.critique_agent import CritiqueAgent
from agents.finalize_agent import FinalizeAgent
from agents.retrieval_agent import RetrievalAgent
from agents.synthesis_agent import SynthesisAgent
from agents.verification_agent import VerificationAgent
from graph.routing import route_after_critique, should_stop
from graph.state import ResearchState
from services import trace_service as ts
from services.llm_client import BudgetExceeded, LLMError


def make_node(agent: BaseAgent):
    async def publish(state: ResearchState, event: str, data: dict[str, Any]) -> None:
        if agent.deps.events is not None:
            await agent.deps.events.publish(uuid.UUID(str(state["run_id"])), event, data)

    async def node(state: ResearchState) -> dict[str, Any]:
        # the writer in revision mode is the one place a revision is certain (routing has several stop rules)
        if agent.name == "synthesis" and state.get("drafts") and state.get("feedback") and not should_stop(state):
            c = state["critiques"][-1]
            gates = c["hard_gate_failures"]
            reason = (f"hard gates failed: {', '.join(gates)}" if gates else
                      f"score {c['overall_score']:.2f} below the pass threshold {c.get('pass_threshold', '')}")
            await publish(state, "revision_requested", {"iteration": int(state.get("iteration", 0)) + 1,
                                                        "reason": reason, "feedback_items": len(state["feedback"])})
        out = await run(state)
        for w in out.get("warnings") or []:  # every agent's warnings, as they are added
            await publish(state, "warning", {"code": w["code"], "detail": w.get("detail", "")})
        return out

    async def run(state: ResearchState) -> dict[str, Any]:
        if agent.name != "finalize" and should_stop(state):  # an earlier node ended the run: skip to finalize
            return {"step_counter": int(state.get("step_counter", 0))}  # an empty update would stop the graph here
        step = {"step_counter": int(state.get("step_counter", 0)) + 1}  # a failed node still used its step index
        try:
            out = await agent.run(dict(state))
        except StopRun:
            return {"cancelled": True}
        except Exception as e:  # noqa: BLE001 - the run must still be closed properly
            # cancel is only checked between agents, so a long agent can fail after the caller asked to stop: the
            # caller's request wins and the run ends cancelled, not failed
            async with agent.deps.sessionmaker() as s:
                if await ts.is_cancel_requested(s, uuid.UUID(str(state["run_id"]))):
                    return {**step, "cancelled": True}
            if isinstance(e, BudgetExceeded):
                return {**step, "budget_exceeded": True, "warnings": [{"code": "BUDGET_EXCEEDED", "detail": str(e)}]}
            if isinstance(e, AgentError):
                return {**step, "error": {"code": e.code, "message": e.message}}
            if isinstance(e, LLMError):
                return {**step, "error": {"code": "LLM_FAILURE", "message": str(e)[:500]}}
            return {**step, "error": {"code": "INTERNAL_ERROR", "message": f"{type(e).__name__}: {e}"[:500]}}
        if agent.name == "critique":  # the loop reads these; they are the graph's, not the agent's, keys
            c = out["critiques"][-1]
            out = {**out, "feedback": c["feedback"], "passed": c["passed"]}
            await publish(state, "critique_result", {
                "iteration": c["iteration"], "overall_score": c["overall_score"], "passed": c["passed"],
                "hard_gate_failures": c["hard_gate_failures"], "feedback_count": len(c["feedback"])})
        return out

    return node


def build_graph(deps: Deps):
    g = StateGraph(ResearchState)
    for agent in (RetrievalAgent(deps), VerificationAgent(deps), SynthesisAgent(deps), CritiqueAgent(deps),
                  FinalizeAgent(deps)):
        g.add_node(agent.name, make_node(agent))
    g.add_edge(START, "retrieval")
    g.add_edge("retrieval", "verification")
    g.add_edge("verification", "synthesis")
    g.add_edge("synthesis", "critique")
    g.add_conditional_edges("critique", route_after_critique, {"synthesis": "synthesis", "finalize": "finalize"})
    g.add_edge("finalize", END)
    return g.compile()


def initial_state(deps: Deps, run_id: Any, query: str, report_type: str, max_iterations: int | None = None,
                  options: dict[str, Any] | None = None) -> ResearchState:
    st = deps.settings
    return {"run_id": str(run_id), "query": query, "report_type": report_type, "options": options or {},
            "iteration": 0, "max_iterations": max_iterations or st.max_revisions, "min_score_gain": st.min_score_gain,
            "step_counter": 0}


async def run_workflow(deps: Deps, state: ResearchState) -> dict[str, Any]:
    """Run to the end (or the run timeout) and return the final state. Finalize always closes the run."""
    run_id = state["run_id"]
    async with deps.sessionmaker() as s:
        await ts.update_run_status(s, uuid.UUID(run_id), "running")
    last: dict[str, Any] = dict(state)
    try:
        async with asyncio.timeout(deps.settings.run_timeout_seconds):
            async for last in build_graph(deps).astream(state, stream_mode="values"):
                pass
    except TimeoutError:
        async with deps.sessionmaker() as s:
            step = await ts.max_step(s, uuid.UUID(run_id))
        last = {**last, "step_counter": step,
                "error": {"code": "TIMEOUT", "message": f"run exceeded {deps.settings.run_timeout_seconds}s"}}
        last = {**last, **await FinalizeAgent(deps).run(last)}
    return last
