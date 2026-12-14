"""Live timeline and per-agent expanders (E2, E3)."""
import json
from typing import Any

import streamlit as st

from dashboard.helpers import esc, timeline

MARK = {"succeeded": "done", "running": "running", "failed": "failed", "pending": "pending", "skipped": "skipped"}


def render(steps: list[dict[str, Any]]) -> None:
    rows = timeline(steps)
    st.dataframe(
        [{"step": r["step"], "agent": r["agent"], "iteration": r["iteration"], "status": MARK.get(r["status"], r["status"]),
          "seconds": r["seconds"], "tokens": r["tokens"]} for r in rows],
        hide_index=True, width="stretch")
    for s in steps:
        title = f"{s['step_index']}. {s['agent']} (iteration {s['iteration']}): {s['status']}, {round((s.get('duration_ms') or 0) / 1000, 1)} s"
        with st.expander(title):
            summary = s.get("output_summary") or {}
            if summary:
                st.markdown("**Output**")
                st.code(json.dumps(summary, indent=1, ensure_ascii=False), language="json")
            for t in s.get("tool_calls") or []:
                ok = "ok" if t.get("ok") else "failed"
                st.markdown(f"- `{esc(t.get('tool'))}` {ok}, {t.get('duration_ms', 0)} ms: {esc(json.dumps(t.get('args') or {}))}")
            if s.get("error"):
                st.error(esc(s["error"]))
