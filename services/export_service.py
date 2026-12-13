"""Report exports. Markdown comes from tools.report_markdown; this adds DOCX (citations and Sources kept)."""
import io
from typing import Any

from docx import Document

from schemas.report_schema import Report, ReportSection

_TAG = {"verified": "", "low_confidence": " (low confidence)", "conflicting": " (sources conflict)"}


def _statement_line(st: Any) -> str:
    return f"{st.text}{_TAG.get(st.confidence_label, '')} [{', '.join(st.citations)}]"


def _section(doc: Any, sec: ReportSection, level: int = 2) -> None:
    doc.add_heading(sec.title, level)
    for st in sec.statements:
        doc.add_paragraph(_statement_line(st), style="List Bullet")
    if sec.table:
        cols = list(sec.table[0])
        t = doc.add_table(rows=1, cols=len(cols))
        t.style = "Table Grid"
        for i, c in enumerate(cols):
            t.rows[0].cells[i].text = c
        for row in sec.table:
            cells = t.add_row().cells
            for i, c in enumerate(cols):
                cell = row.get(c)
                cells[i].text = (cell.value + (f" [{', '.join(cell.citations)}]" if cell.citations else "")) if cell else ""


def docx_bytes(content: dict[str, Any]) -> bytes:
    r = Report.model_validate(content)
    doc = Document()
    doc.add_heading(r.title, 0)
    doc.add_paragraph(f"{r.query} (revision {r.revision}, {r.generated_at})")
    _section(doc, r.executive_summary)
    for sec in r.sections:
        _section(doc, sec)
    n = r.confidence_notes
    if n.conflicts or n.low_confidence or n.limitations:
        doc.add_heading("Confidence notes", 2)
        for c in n.conflicts:
            doc.add_paragraph(f"Sources disagree: {c.topic}" + (f". {c.note}" if c.note else ""))
            for p in c.positions:
                doc.add_paragraph(_statement_line(p), style="List Bullet")
        for st in n.low_confidence:
            doc.add_paragraph(_statement_line(st), style="List Bullet")
        for lim in n.limitations:
            doc.add_paragraph(lim, style="List Bullet")
    doc.add_heading("Sources", 2)
    for s in r.sources:
        doc.add_paragraph(f"{s.source_ref}: {s.title}, {s.domain}" + (f" ({s.url})" if s.url else ""), style="List Bullet")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
