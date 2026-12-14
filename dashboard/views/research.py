"""Research: ask a question (E1) and follow the run live, then read the results."""
import json
from pathlib import Path

import streamlit as st

from dashboard.api_client import ApiError
from dashboard.components import run_view
from dashboard.state import client

SEED = Path(__file__).resolve().parents[2] / "db" / "seed" / "demo_run.json"
TYPES = {"competitor_brief": "Competitor brief", "sales_call_prep": "Sales call prep",
         "regulatory_summary": "Regulatory summary"}

api = client()
st.title("Research")

with st.form("ask"):
    query = st.text_area("Question", placeholder="Compare 2026 pricing of Notion, Coda and Airtable", max_chars=2000)
    rtype: str = st.selectbox("Report type", list(TYPES), format_func=lambda t: TYPES[t]) or "competitor_brief"
    with st.expander("Advanced options"):
        c1, c2 = st.columns(2)
        loops = c1.slider("Max revisions", 1, 5, 3)
        threshold = c2.slider("Pass threshold", 0.50, 0.95, 0.80, 0.01)
        kb = c1.toggle("Use internal documents", True)
        web = c2.toggle("Use web search", True)
    if st.form_submit_button("Start research", type="primary"):
        try:
            out = api.submit(query.strip(), rtype, {"max_iterations": loops, "pass_threshold": threshold,
                                                    "use_internal_kb": kb, "use_web_search": web})
            st.session_state.run_id = out["run_id"]
        except ApiError as e:
            st.error(e.message)

if SEED.exists() and st.button("Open the demo run (recorded real run, no API cost)"):
    st.session_state.run_id = json.loads(SEED.read_text(encoding="utf8"))["run_id"]

if rid := st.session_state.get("run_id"):
    st.divider()
    run_view.render(api, rid)
