"""Pure helpers for the dashboard: shape API responses for display. No Streamlit and no network here (tested on the
real demo run in db/seed)."""
import re
from typing import Any

_MD = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$])")
STATUS_COLOUR = {"verified": "green", "low_confidence": "orange", "conflicting": "red", "unsupported": "gray"}
AGENTS = ("retrieval", "verification", "synthesis", "critique", "finalize")


def esc(text: Any) -> str:
    """Markdown-escape untrusted text (source titles, excerpts, model output) so it can never inject links, images or
    HTML into the page."""
    return _MD.sub(r"\\\1", str(text or ""))


def citation_map(sources: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """chunk_ref -> {title, url, domain, origin, text} from GET /sources?include_chunks=true."""
    out: dict[str, dict[str, Any]] = {}
    for s in sources.get("sources", []):
        for c in s.get("chunks", []):
            out[c["chunk_ref"]] = {"title": s["title"], "url": s.get("url"), "domain": s["domain"],
                                   "origin": s["origin"], "text": c["text"]}
    return out


def timeline(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per agent step, plus pending rows for the agents not reached yet (first pass only)."""
    rows = [{"step": s["step_index"], "agent": s["agent"], "iteration": s["iteration"], "status": s["status"],
             "seconds": round((s.get("duration_ms") or 0) / 1000, 1),
             "tokens": (s.get("tokens_in") or 0) + (s.get("tokens_out") or 0),
             "summary": s.get("output_summary") or {}} for s in steps]
    seen = {r["agent"] for r in rows}
    if not any(r["agent"] == "finalize" for r in rows):
        rows += [{"step": None, "agent": a, "iteration": None, "status": "pending", "seconds": None, "tokens": None,
                  "summary": {}} for a in AGENTS if a not in seen]
    return rows


def critique_series(revisions: dict[str, Any]) -> list[dict[str, Any]]:
    """Per revision: score, passed, hard-gate failures, feedback count (revisions without a critique are skipped)."""
    out = []
    for r in revisions.get("revisions", []):
        c = r.get("critique")
        if c:
            out.append({"revision": r["revision"], "score": c["overall_score"], "passed": c["passed"],
                        "gates": c.get("hard_gate_failures") or [], "feedback": len(c.get("feedback") or [])})
    return out


def loop_verdict(series: list[dict[str, Any]]) -> str:
    passed = [s["revision"] for s in series if s["passed"]]
    if passed:
        first = "first try" if passed[0] == 1 else f"revision {passed[0]}"
        return f"Passed at {first}"
    return "Best effort: no revision passed the critique" if series else "Not critiqued yet"


def conflict_groups(claims: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Conflicting claims, grouped: claims sharing a conflict_group_id sit side by side; a lone conflicting claim is
    its own group (its contradicting evidence shows the other side)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in claims:
        if c["status"] == "conflicting":
            groups.setdefault(c.get("conflict_group_id") or c["claim_ref"], []).append(c)
    return list(groups.values())


def statements(report: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """(section title, statement) in reading order: summary, sections, then conflicts and low-confidence notes."""
    out = [(report["executive_summary"]["title"], s) for s in report["executive_summary"].get("statements", [])]
    for sec in report.get("sections", []):
        out += [(sec["title"], s) for s in sec.get("statements", [])]
    notes = report.get("confidence_notes") or {}
    for c in notes.get("conflicts", []):
        out += [(f"Conflict: {c['topic']}", s) for s in c.get("positions", [])]
    out += [("Lower-confidence findings", s) for s in notes.get("low_confidence", [])]
    return out
