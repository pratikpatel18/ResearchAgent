"""Conflicts side by side, never silently resolved (E5)."""
from typing import Any

import streamlit as st

from dashboard.helpers import conflict_groups, esc


def _evidence(c: dict[str, Any], stance: str) -> None:
    for e in c.get("evidence") or []:
        if e["stance"] == stance:
            val = f" ({esc(e['extracted_value'])})" if e.get("extracted_value") else ""
            st.markdown(f"- `{esc(e['chunk_ref'])}`{val}: {esc((e.get('excerpt') or '')[:160])}")


def render(claims: list[dict[str, Any]]) -> None:
    groups = conflict_groups(claims)
    if not groups:
        st.info("No conflicting claims in this run.")
        return
    st.caption(f"{len(groups)} conflict(s). Each side keeps its own sources; the report shows both.")
    for g in groups:
        with st.container(border=True):
            cols = st.columns(max(len(g), 2))
            for col, c in zip(cols, g, strict=False):
                with col:
                    st.markdown(f"**{esc(c['claim_ref'])}** :red-badge[conflicting] confidence {c['confidence']:.2f}")
                    st.markdown(esc(c["text"]))
                    st.caption("Supported by")
                    _evidence(c, "supports")
            if len(g) == 1:  # a lone claim: the other side is the evidence that contradicts it
                with cols[1]:
                    st.markdown("**The other side**")
                    st.caption("Contradicted by")
                    _evidence(g[0], "contradicts")
