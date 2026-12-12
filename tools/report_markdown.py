"""Report -> Markdown (what the user reads and downloads)."""
from schemas.report_schema import CitedStatement, Report, ReportSection

_TAG = {"verified": "", "low_confidence": " *(low confidence)*", "conflicting": " *(sources conflict)*"}


def _st(s: CitedStatement) -> str:
    return f"- {s.text}{_TAG[s.confidence_label]} [{', '.join(s.citations)}]"


def _section(sec: ReportSection, level: str = "##") -> list[str]:
    out = [f"{level} {sec.title}", ""] + [_st(s) for s in sec.statements]
    if sec.table:
        cols = list(sec.table[0])
        out += ["", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        for row in sec.table:
            cells = [(c.value + (f" [{', '.join(c.citations)}]" if c.citations else "")) if (c := row.get(k)) else ""
                     for k in cols]
            out.append("| " + " | ".join(cells).replace("\n", " ") + " |")
    return out + [""]


def render_markdown(r: Report) -> str:
    out = [f"# {r.title}", "", f"*{r.query}* · revision {r.revision} · {r.generated_at}", ""]
    out += _section(r.executive_summary)
    for sec in r.sections:
        out += _section(sec)
    n = r.confidence_notes
    if n.conflicts or n.low_confidence or n.limitations:
        out += ["## Confidence notes", ""]
        for c in n.conflicts:
            out += [f"**Conflict: {c.topic}**"] + [_st(p) for p in c.positions] + ([c.note] if c.note else []) + [""]
        if n.low_confidence:
            out += ["**Lower-confidence findings**"] + [_st(s) for s in n.low_confidence] + [""]
        if n.limitations:
            out += ["**Limitations**"] + [f"- {x}" for x in n.limitations] + [""]
    out += ["## Sources", ""]
    for s in r.sources:
        out.append(f"- **{s.source_ref}** {s.title}, {s.domain}" + (f" ({s.url})" if s.url else " (internal)"))
    return "\n".join(out) + "\n"
