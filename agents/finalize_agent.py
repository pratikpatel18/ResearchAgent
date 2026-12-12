"""Finalize: choose the best revision, write the final report and close the run (always runs, even after a cancel)."""
import uuid
from typing import Any

from agents.base import BaseAgent, Ctx
from agents.finalize_pure import pick_best
from services import trace_service as ts


class FinalizeAgent(BaseAgent):
    name = "finalize"
    owned_keys = frozenset({"final_report", "final_revision", "passed", "outcome", "warnings"})
    check_cancel = False

    async def execute(self, state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        run_id = ctx.run_id
        err = state.get("error") or {}
        warnings: list[Any] = []
        best, crit = pick_best(state.get("drafts") or [], state.get("critiques") or [])
        llm = self.deps.llm
        t_in, t_out, cost = int(getattr(llm, "tokens_in", 0)), int(getattr(llm, "tokens_out", 0)), float(getattr(llm, "spent_usd", 0.0))
        async with self.deps.sessionmaker() as s:
            await ts.close_dangling_traces(s, run_id, "interrupted before it finished")
            if state.get("cancelled"):
                status, outcome, code, msg = "cancelled", "cancelled", None, "cancelled by the caller"
            elif best is None:
                code = err.get("code") or ("BUDGET_EXCEEDED" if state.get("budget_exceeded") else "INTERNAL_ERROR")
                status, outcome, msg = "failed", "failed", err.get("message") or "no report draft was produced"
            else:
                status, code, msg = "completed", None, None
                outcome = "passed" if crit and crit["passed"] else "best_effort"
                if err:
                    warnings.append({"code": err["code"], "detail": err["message"]})
                if crit is None:
                    warnings.append({"code": "unreviewed_draft", "detail": "the returned draft was never critiqued"})
            score = float(crit["overall_score"]) if crit else None
            if status == "completed" and best is not None:
                await ts.insert_report(s, run_id, uuid.UUID(best["revision_id"]), best["report"], best["markdown"],
                                       score or 0.0, outcome)
            await ts.finish_run(
                s, run_id, status, outcome, error_code=code, error_message=msg, final_score=score,
                passed=bool(crit["passed"]) if crit else None, iterations=int(state.get("iteration", 0)),
                warnings=[*(state.get("warnings") or []), *warnings], tokens_in=t_in,
                tokens_out=t_out, cost_usd=cost)
        keep = status == "completed" and best is not None
        await ctx.progress("finalized", status=status, outcome=outcome, revision=best["revision"] if best else None)
        return {"final_report": best["report"] if keep and best else None,
                "final_revision": best["revision"] if keep and best else None,
                "passed": bool(crit and crit["passed"]), "outcome": outcome, "warnings": warnings}
