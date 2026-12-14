"""Report viewer: every statement with its confidence colour and clickable citations (E4, E5 colours)."""
from typing import Any

import streamlit as st

from dashboard.helpers import STATUS_COLOUR, esc, statements


def citation(ref: str, cmap: dict[str, dict[str, Any]]) -> None:
    src = cmap.get(ref)
    with st.popover(ref):
        if not src:
            st.caption("no excerpt stored for this citation")
            return
        st.markdown(f"**{esc(src['title'])}**  \n{esc(src['domain'])} · {esc(src['origin'])}")
        if src.get("url"):
            st.link_button("Open source", src["url"])
        st.text(src["text"][:1500])  # plain text: source content is never rendered as markdown or HTML


def render(report: dict[str, Any], cmap: dict[str, dict[str, Any]]) -> None:
    st.subheader(esc(report["title"]))
    st.caption(f"Revision {report.get('revision')} · generated {report.get('generated_at', '')[:19].replace('T', ' ')} UTC")
    section = None
    for i, (title, s) in enumerate(statements(report)):
        if title != section:
            section = title
            st.markdown(f"#### {esc(title)}")
        label = s.get("confidence_label", "verified")
        st.markdown(f"{esc(s['text'])} :{STATUS_COLOUR.get(label, 'gray')}-badge[{label.replace('_', ' ')}]")
        with st.container(horizontal=True, key=f"cites-{i}"):
            for ref in s.get("citations", []):
                citation(ref, cmap)
    for sec in report.get("sections", []):
        if sec.get("table"):
            st.markdown(f"#### {esc(sec['title'])} (table)")
            st.dataframe([{k: f"{c['value']} [{', '.join(c.get('citations') or [])}]" for k, c in row.items()}
                          for row in sec["table"]], hide_index=True, width="stretch")
    limits = (report.get("confidence_notes") or {}).get("limitations") or []
    if limits:
        st.markdown("#### Limitations")
        for x in limits:
            st.markdown(f"- {esc(x)}")
    st.markdown("#### Sources")
    for s in report.get("sources", []):
        st.markdown(f"- **{esc(s['source_ref'])}** {esc(s['title'])} ({esc(s['domain'])}, {esc(s['origin'])})")
