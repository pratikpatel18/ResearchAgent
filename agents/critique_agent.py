"""Critique Agent (the editor): deterministic gates first, then an LLM rubric; a failed gate can never pass."""
import asyncio
import uuid
from dataclasses import asdict
from typing import Any

from pydantic import ValidationError

from agents.base import AgentError, BaseAgent, Ctx
from agents.critique_pure import (
    GATE_ORDER,
    apply_coverage_cap,
    decide_pass,
    deterministic_feedback,
    hard_gates,
    is_vague,
    merge_feedback,
    weighted_score,
)
from agents.synthesis_agent import TEMPLATES
from agents.synthesis_pure import plan_sections
from schemas.llm_schema import RubricOutput
from schemas.report_schema import CritiqueResult, FeedbackItem, Report
from services import trace_service as ts
from services.llm_client import SchemaValidationFailed
from services.prompts import load_prompt, render
from tools.citation_checker import CitationCheck, check_citations
from tools.report_markdown import render_markdown

DIMENSIONS = {"factual_grounding", "completeness", "source_coverage", "confidence_calibration", "clarity"}
RETRY_NOTE = ("## Your previous feedback was too vague\nThese instructions were rejected because they name no claim, "
              "citation, section or quote: {bad}\nReturn the full JSON again with concrete feedback for those points "
              "(or leave them out).")


def resolve_required(report: Report, plan: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Required template sections as (key the writer used, title); an entity section 'findings:Acme' matches
    the writer's 'findings:Acme Analytics'."""
    have = [s.key for s in report.sections if s.statements]
    out = []
    for s in plan:
        if not s.get("required"):
            continue
        k = s["key"].lower()
        hit = next((h for h in have if h.lower() == k or (s.get("repeat_per_entity") and h.lower().startswith(k))), None)
        out.append((hit or s["key"], s["title"]))
    return out


class CritiqueAgent(BaseAgent):
    name = "critique"
    owned_keys = frozenset({"critiques", "warnings"})

    def __init__(self, deps: Any):
        super().__init__(deps)
        self.prompt_version, self._prompt = load_prompt("critique")

    def _prompt_for(self, state: dict[str, Any], report: Report, check: CitationCheck, gates: list[str],
                    missing: list[tuple[str, str]], retry_note: str = "") -> str:
        claims = "\n".join(f"{c['claim_ref']} | {c['status']} | {c['text']}" for c in state["claims"])
        found = [f"hard gates failed: {', '.join(gates) or 'none'}", f"coverage ratio: {check.coverage:.2f}"]
        found += [f"missing required section: {t}" for _, t in missing]
        return render(self._prompt, query=state["query"], sub_queries="; ".join(state.get("sub_queries") or []) or "n/a",
                      claims=claims, findings="\n".join(f"- {f}" for f in found), report=render_markdown(report),
                      retry_note=retry_note)

    async def _rubric(self, prompt: str) -> RubricOutput:
        try:
            r = await self.deps.llm.complete_json(RubricOutput, prompt, purpose="critique", tier="main")
        except SchemaValidationFailed as e:
            raise AgentError("SCHEMA_VALIDATION_FAILED", str(e)) from e
        if missing := DIMENSIONS - set(r.scores):
            raise AgentError("SCHEMA_VALIDATION_FAILED", f"rubric is missing scores: {sorted(missing)}")
        return r

    async def _concrete_feedback(self, rubric: RubricOutput, prompt: str, warnings: list[str]) -> list[FeedbackItem]:
        """Vague items are sent back once; whatever is still vague is dropped."""
        bad = [f for f in rubric.feedback if is_vague(f.instruction)]
        good = [f for f in rubric.feedback if not is_vague(f.instruction)]
        if bad:
            note = RETRY_NOTE.format(bad="; ".join(repr(f.instruction) for f in bad))
            try:
                again = await self.deps.llm.complete_json(
                    RubricOutput, prompt.replace("{retry_note}", "") + "\n" + note, purpose="critique_retry", tier="main")
                good += [f for f in again.feedback if not is_vague(f.instruction)]
            except SchemaValidationFailed:
                pass
            warnings.append(f"vague_feedback_regenerated:{len(bad)}")
        return good

    async def execute(self, state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        d = self.deps
        draft = state["drafts"][-1]
        claims = state["claims"]
        warnings: list[str] = []
        iteration = int(draft["revision"])
        threshold = d.settings.critique_pass_threshold
        prev = (state.get("critiques") or [None])[-1]
        try:  # HG4: the draft must be a valid Report
            report = Report.model_validate(draft["report"])
        except ValidationError as e:
            res = self._result(iteration, {k: 0.0 for k in ("factual_grounding", "completeness", "source_coverage",
                                                          "confidence_calibration", "clarity")}, ["HG4"], threshold, [
                FeedbackItem(section_key="report", issue="Schema invalid", severity="critical",
                             instruction=f"The draft does not match the report schema ({str(e)[:150]}); regenerate it.")], {})
            await self._persist(ctx, draft, res)
            return {"critiques": [res], "warnings": []}

        plan = plan_sections(TEMPLATES, report.report_type, claims)
        required = resolve_required(report, plan)
        chunk_text = {c["chunk_ref"]: c["text"] for c in state["chunks"]}
        check = await asyncio.to_thread(check_citations, report, chunk_text, claims, d.embedder, required,
                                        state.get("sub_queries") or [])
        gates = hard_gates(report, check, claims)
        lims = " ".join(report.confidence_notes.limitations).lower()
        present = {k for k, _ in required if any(s.key == k and s.statements for s in report.sections)}
        missing = [(k, t) for k, t in required if k not in present and t.lower() not in lims]
        regressions = [g for g in gates if prev is not None and g not in prev["hard_gate_failures"]]
        det = deterministic_feedback(report, check, claims, missing, regressions)

        prompt = self._prompt_for(state, report, check, gates, missing)
        rubric = await self._rubric(prompt)
        llm_fb = await self._concrete_feedback(rubric, prompt, warnings)
        scores = apply_coverage_cap({str(k): v for k, v in rubric.scores.items()}, check.coverage)
        feedback = merge_feedback(det, llm_fb)
        res = self._result(iteration, scores, gates, threshold, feedback, {**asdict(check), "ok": check.ok},
                           rubric.rationale)
        await self._persist(ctx, draft, res)
        await ctx.progress("critiqued", overall=res["overall_score"], gates=gates, passed=res["passed"])
        return {"critiques": [res], "warnings": [{"code": "critique_note", "detail": w} for w in warnings]}

    @staticmethod
    def _result(iteration: int, scores: dict[str, float], gates: list[str], threshold: float,
                feedback: list[FeedbackItem], check: dict[str, Any], rationale: str = "") -> dict[str, Any]:
        overall = weighted_score(scores)
        gates = sorted(gates, key=GATE_ORDER.index)
        r = CritiqueResult(iteration=iteration, scores=scores, overall_score=overall, hard_gate_failures=gates,
                           passed=decide_pass(overall, gates, threshold), feedback=feedback, citation_check=check)
        return {**r.model_dump(mode="json"), "pass_threshold": threshold, "rationale": rationale}

    async def _persist(self, ctx: Ctx, draft: dict[str, Any], res: dict[str, Any]) -> None:
        async with self.deps.sessionmaker() as s:
            await ts.insert_critique(s, ctx.run_id, uuid.UUID(draft["revision_id"]), res)
            await s.commit()

    def summarize(self, out: dict[str, Any]) -> dict[str, Any]:
        c = out["critiques"][0]
        return {"iteration": c["iteration"], "overall": c["overall_score"], "gates": c["hard_gate_failures"],
                "passed": c["passed"], "feedback": len(c["feedback"])}
