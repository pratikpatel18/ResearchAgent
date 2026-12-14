"""Synthesis Agent (the writer): claim table -> cited report draft. Never sees raw chunks."""
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from agents.base import AgentError, BaseAgent, Ctx
from agents.synthesis_pure import compact_draft, numeric_pricing_entities, plan_sections, sanitize, usable
from schemas.llm_schema import SynthesisDraft
from schemas.report_schema import ChangeItem, CitedStatement, Report, SourceEntry, SynthesisOutput
from services import trace_service as ts
from services.llm_client import LLMFailure, SchemaValidationFailed
from services.prompts import load_prompt, render
from tools.report_markdown import render_markdown

TEMPLATES = yaml.safe_load((Path(__file__).parents[1] / "config" / "templates.yaml").read_text(encoding="utf8"))


def claim_table(claims: list[dict[str, Any]]) -> str:
    def other_side(c: dict[str, Any]) -> str:
        """A conflicting claim lists what contradicts it, so the writer can show both values."""
        word = "contradicted by" if c["status"] == "conflicting" else "dissent from"  # dissent: outvoted by a majority
        return "".join(f" | {word} {e['chunk_ref']}" + (f" ({e['extracted_value']})" if e.get("extracted_value") else "")
                       for e in c.get("evidence", []) if e["stance"] == "contradicts" and c["status"] != "unsupported"
                       and e["chunk_ref"] in c["allowed_citations"])

    return "\n".join(
        f"{c['claim_ref']} | {c['status']} | {c['confidence']:.3f} | {(c.get('conflict_group_id') or '')[:8]} | "
        f"{c['text']} | {c['value'] or ''} {c['unit'] or ''} | {c['time_period'] or ''} | "
        f"{', '.join(c['allowed_citations'])}{other_side(c)}" for c in claims)


def statements_of(r: Report | SynthesisDraft) -> list[tuple[str, int, CitedStatement]]:
    """(section_key, statement_idx, statement) for every statement, for the citation map."""
    out = [("executive_summary", i, s) for i, s in enumerate(r.executive_summary.statements)]
    for sec in r.sections:
        out += [(sec.key, i, s) for i, s in enumerate(sec.statements)]
    n = r.confidence_notes
    out += [("conflicts", i, p) for i, p in enumerate(p for c in n.conflicts for p in c.positions)]
    out += [("low_confidence", i, s) for i, s in enumerate(n.low_confidence)]
    return out


def cited_refs(r: Report | SynthesisDraft) -> set[str]:
    refs = {c for _, _, s in statements_of(r) for c in s.citations}
    refs |= {c for sec in r.sections for row in sec.table or [] for cell in row.values() for c in cell.citations}
    return refs


class SynthesisAgent(BaseAgent):
    name = "synthesis"
    owned_keys = frozenset({"drafts", "iteration", "warnings"})

    def __init__(self, deps: Any):
        super().__init__(deps)
        self.prompt_version, self._prompt = load_prompt("synthesis")

    def _prompt_for(self, state: dict[str, Any], claims: list[dict[str, Any]], sections: list[dict[str, Any]],
                    chunks: list[dict[str, Any]], with_prev: bool = True) -> str:
        ok = usable(claims)
        srcs = {c["source_ref"]: c for c in chunks}
        n_price = len(numeric_pricing_entities(ok))
        pricing = ("A `pricing_comparison` section IS required: a table with columns competitor, change, current_price "
                   "where known." if any(s["key"] == "pricing_comparison" for s in sections) else
                   f"Do NOT write a pricing table or a pricing_comparison section ({n_price} competitor(s) with numeric prices).")
        rev = ""
        if state.get("drafts") and state.get("feedback"):
            prev = state["drafts"][-1]["report"]
            fb = "\n".join(f"{i}. [{f['severity']}] section {f['section_key']}: {f['instruction']}"
                           for i, f in enumerate(state["feedback"]))
            rev = ("## REVISION MODE\nThis is a revision. Handle EVERY numbered feedback item below: put one entry in "
                   "`changes_made` per item (`addressed`, or `rejected` with a reason). Keep content that was already "
                   "correct. Do not break anything that already passed. Return the full corrected report as JSON in "
                   "the required schema.\n\n"
                   f"Feedback:\n{fb}")
            rev += (f"\n\nPrevious draft (one line per statement: text {{cite ...; claims ...; label}}):\n{compact_draft(prev)}"
                    if with_prev else "\n\nThe previous draft is too long to include: write the report again from the "
                    "claim table, applying every feedback item.")
        return render(
            self._prompt, report_type=state.get("report_type", "competitor_brief"), query=state["query"],
            sub_queries="; ".join(state.get("sub_queries") or []) or "n/a",
            sections="\n".join(f"- {s['key']}: {s['title']} ({'required' if s.get('required') else 'optional'}). "
                               f"{s.get('guidance', '')}" for s in sections),
            pricing_note=pricing, claims=claim_table(ok),
            sources="\n".join(f"{r}: {c['title']} ({c['domain']})" for r, c in srcs.items()), revision_block=rev)

    async def execute(self, state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        d = self.deps
        claims, chunks = state["claims"], state["chunks"]
        rtype = state.get("report_type", "competitor_brief")
        ok = usable(claims)
        if not ok:
            raise AgentError("INSUFFICIENT_EVIDENCE", "no supported claims to write a report from")
        sections = plan_sections(TEMPLATES, rtype, claims)
        prompt = self._prompt_for(state, claims, sections, chunks)
        trimmed = False
        try:
            try:
                raw = await d.llm.complete_json(SynthesisDraft, prompt, purpose="synthesize", tier="main", temperature=0.3)
            except LLMFailure as e:
                # 413: the request is bigger than the provider's whole per-minute budget (Groq free tier: 8,000), so it can
                # never succeed. A revision then goes without the previous draft: the claim table and feedback still fit.
                if not (str(e).startswith("413") and "Previous draft" in prompt):
                    raise
                trimmed = True
                prompt = self._prompt_for(state, claims, sections, chunks, with_prev=False)
                raw = await d.llm.complete_json(SynthesisDraft, prompt, purpose="synthesize", tier="main", temperature=0.3)
        except SchemaValidationFailed as e:
            raise AgentError("SCHEMA_VALIDATION_FAILED", str(e)) from e
        draft, fixes = sanitize(raw, claims, sections)
        revision = len(state.get("drafts") or []) + 1
        fb_n = len(state.get("feedback") or []) if revision > 1 else 0
        changes = [c for c in draft.changes_made if 0 <= c.feedback_idx < fb_n]
        for i in sorted(set(range(fb_n)) - {c.feedback_idx for c in changes}):
            changes.append(ChangeItem(feedback_idx=i, action="rejected", reason="The writer did not address this item."))
            fixes.append(f"feedback item {i} was not accounted for by the writer")
        if not draft.sections:
            raise AgentError("INSUFFICIENT_EVIDENCE", "the report has no sections after citation checks")

        by_src = {c["source_ref"]: c for c in chunks}
        now = datetime.now(UTC).isoformat(timespec="seconds")
        used = sorted({c.split("-")[0] for c in cited_refs(draft)}, key=lambda s: int(s[1:]))
        sources = [SourceEntry(source_ref=s, title=by_src[s]["title"], url=by_src[s].get("url"), domain=by_src[s]["domain"],
                               origin=by_src[s]["origin"], published_at=by_src[s].get("published_at"),
                               retrieved_at=now)  # shortcut: retrieval time is not carried in state; use draft time
                   for s in used if s in by_src]
        report = Report(title=draft.title, query=state["query"], report_type=rtype,
                        executive_summary=draft.executive_summary, sections=draft.sections,
                        confidence_notes=draft.confidence_notes, sources=sources, generated_at=now, revision=revision)
        out = SynthesisOutput(report=report, changes_made=changes)
        md = render_markdown(report)
        rev_id = await self._persist(ctx, out, md, claims, chunks)
        await ctx.progress("drafted", revision=revision, fixes=len(fixes))
        draft_row = {"revision": revision, "revision_id": str(rev_id), "report": report.model_dump(mode="json"),
                     "markdown": md, "changes_made": [c.model_dump() for c in changes]}
        return {"drafts": [draft_row], "iteration": revision,
                "warnings": [{"code": "synthesis_fix", "detail": f} for f in fixes]
                + ([{"code": "revision_prompt_trimmed", "detail": f"revision {revision} was written without the previous "
                     "draft: the full request exceeded the provider's per-minute token limit"}] if trimmed else [])}

    async def _persist(self, ctx: Ctx, out: SynthesisOutput, md: str, claims: list[dict[str, Any]],
                       chunks: list[dict[str, Any]]) -> uuid.UUID:
        chunk_id = {c["chunk_ref"]: uuid.UUID(c["chunk_id"]) for c in chunks}
        claim_id = {c["claim_ref"]: uuid.UUID(c["claim_id"]) for c in claims if c.get("claim_id")}
        async with self.deps.sessionmaker() as s:
            rid = await ts.insert_revision(s, ctx.run_id, out.report.revision, out.report.model_dump(mode="json"), md,
                                           [c.model_dump() for c in out.changes_made])
            for key, i, st in statements_of(out.report):
                for ref in st.citations:
                    if ref in chunk_id:
                        await ts.insert_report_citation(s, rid, key, i, claim_id.get(st.claim_refs[0]), chunk_id[ref])
            await s.commit()
        return rid

    def summarize(self, out: dict[str, Any]) -> dict[str, Any]:
        d = out["drafts"][0]
        return {"revision": d["revision"], "sections": len(d["report"]["sections"]), "fixes": len(out["warnings"])}
