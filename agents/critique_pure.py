"""Pure critique logic: hard gates, weighted score, deterministic feedback, vague-feedback filter. No I/O, no LLM."""
import re
from typing import Any

from schemas.report_schema import FeedbackItem, Report
from tools.citation_checker import CitationCheck

WEIGHTS = {"factual_grounding": 0.35, "completeness": 0.25, "source_coverage": 0.20,
           "confidence_calibration": 0.10, "clarity": 0.10}
GATE_ORDER = ["HG1", "HG2", "HG3", "HG4", "HG5", "HG6", "HG7"]
MAX_FEEDBACK = 12
_SEV = {"critical": 0, "major": 1, "minor": 2}


def shown_conflict_refs(report: Report) -> set[str]:
    return {r for n in report.confidence_notes.conflicts for p in n.positions for r in p.claim_refs}


def hidden_conflicts(report: Report, claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    shown = shown_conflict_refs(report)
    return [c for c in claims if c["status"] == "conflicting" and c["claim_ref"] not in shown]


def hard_gates(report: Report, check: CitationCheck, claims: list[dict[str, Any]]) -> list[str]:
    """HG4 (schema) is decided by the caller: a Report that parsed has passed it."""
    fails = []
    if check.uncited:
        fails.append("HG1")
    if check.missing_ids:
        fails.append("HG2")
    if hidden_conflicts(report, claims):
        fails.append("HG3")
    if check.unsupported_leaks:
        fails.append("HG5")
    if check.foreign_citations:
        fails.append("HG6")
    if check.label_mismatches:
        fails.append("HG7")
    return fails


def weighted_score(scores: dict[str, float]) -> float:
    return round(sum(w * min(max(scores[k], 0.0), 1.0) for k, w in WEIGHTS.items()), 3)


def apply_coverage_cap(scores: dict[str, float], coverage: float) -> dict[str, float]:
    """completeness = min(LLM completeness, deterministic coverage ratio)."""
    return {**scores, "completeness": min(scores["completeness"], coverage)}


def decide_pass(overall: float, gates: list[str], threshold: float) -> bool:
    return overall >= threshold and not gates  # a high score can never override a failed gate


# ---------------------------------------------------------------- feedback
_VAGUE = re.compile(r"^(improve|enhance|polish|refine|make (it|this|the \w+) (better|clearer|more \w+)|be (more )?\w+er|"
                    r"add more (detail|information|context)|expand|clarify)\b", re.IGNORECASE)
_SPECIFIC = re.compile(r"\bK\d+\b|\bS\d+-C\d+\b|['\"‘“].+['\"’”]|findings:|executive_summary|confidence_notes|"
                       r"pricing_comparison|\bstatement \d+", re.IGNORECASE)


def is_vague(instruction: str) -> bool:
    """Vague = a generic opener or too short, and it names no claim, citation, quoted text or section."""
    s = instruction.strip()
    if _SPECIFIC.search(s):
        return False
    return len(s.split()) < 6 or bool(_VAGUE.match(s))


def _section_of(where: str) -> str:
    if where.startswith(("conflict", "low_confidence", "limitations")):
        return "confidence_notes"
    return where.split(":")[0] if where not in ("title",) else "title"


def _find_sections(report: Report, cite: str) -> list[str]:
    keys = []
    for s in [report.executive_summary, *report.sections]:
        hit = any(cite in st.citations for st in s.statements) or any(
            cite in cell.citations for row in s.table or [] for cell in row.values())
        if hit:
            keys.append(s.key)
    return keys or ["report"]


def deterministic_feedback(report: Report, check: CitationCheck, claims: list[dict[str, Any]],
                           missing_sections: list[tuple[str, str]], regressions: list[str]) -> list[FeedbackItem]:
    out: list[FeedbackItem] = []

    def add(sec: str, severity: str, instruction: str) -> None:
        out.append(FeedbackItem(section_key=sec, issue=instruction.split(":")[0][:80], severity=severity,  # type: ignore[arg-type]
                                instruction=instruction))

    for g in regressions:
        add("report", "critical", f"Regression: {g} passed in the previous revision but fails now; restore what the previous revision did right for {g}.")
    for u in check.uncited:
        add(_section_of(u["where"]), "critical",
            f"Remove or rewrite '{u['text'][:70]}' in {u['where']}: it states a number or date without a citation. "
            "Move the fact into a cited statement or delete it.")
    for cid in check.missing_ids:
        for sec in _find_sections(report, cid):
            add(sec, "critical", f"Citation {cid} in {sec} does not exist in this run; remove it or cite a real allowed citation.")
    for h in hidden_conflicts(report, claims):
        add("confidence_notes", "critical",
            f"Add a conflict note that shows {h['claim_ref']} ('{h['text'][:60]}') and its competing value; never hide a conflict.")
    for lk in check.unsupported_leaks:
        add(_section_of(lk["section"]), "critical",
            f"Remove statement {lk['idx'] + 1} in {lk['section']}: it states {', '.join(lk['claims'])}, which has no supporting evidence.")
    for f in check.foreign_citations:
        sec = _section_of(f["section"])
        if f["unknown_claim_refs"]:
            add(sec, "critical", f"Statement {f['idx'] + 1} in {f['section']} refers to unknown claims {f['unknown_claim_refs']}; use only claims from the table.")
        if f["citations"]:
            add(sec, "critical", f"Statement {f['idx'] + 1} in {f['section']} cites {f['citations']}, which is not evidence for its claims; cite only their allowed citations.")
    for m in check.label_mismatches:
        add(_section_of(m["section"]), "critical",
            f"Set the label of statement {m['idx'] + 1} in {m['section']} to '{m['expected']}' (the weakest status of its claims, "
            f"not '{m['label']}') and phrase it to match.")
    for key, title in missing_sections:
        add(key, "major", f"Add the '{title}' section ({key}) from the claims about it, or list it in limitations as "
                          f"'No verified information found on {title}'.")
    for n in check.numeric_mismatch:
        add(_section_of(n["section"]), "major",
            f"Statement {n['idx'] + 1} in {n['section']} contains numbers {n['numbers_missing']} that its cited passages do not; fix the number or the citation.")
    for w in check.weak_support:
        add(_section_of(w["section"]), "minor",
            f"Statement {w['idx'] + 1} in {w['section']} is only weakly supported by its cited passages; reword it to what they say.")
    return out


def merge_feedback(deterministic: list[FeedbackItem], llm: list[FeedbackItem]) -> list[FeedbackItem]:
    seen = {(f.section_key, f.instruction) for f in deterministic}
    allf = deterministic + [f for f in llm if (f.section_key, f.instruction) not in seen]
    return sorted(allf, key=lambda f: _SEV[f.severity])[:MAX_FEEDBACK]  # stable: critical first
