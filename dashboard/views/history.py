"""Run history (E7): filter, open, delete."""
import streamlit as st

from dashboard.api_client import ApiError
from dashboard.helpers import esc
from dashboard.state import client

PAGE = 25
api = client()
st.title("Run history")

c1, c2, c3 = st.columns([2, 1, 1])
q = c1.text_input("Search questions")
status = c2.selectbox("Status", ["", "completed", "running", "queued", "failed", "cancelled"])
page = c3.number_input("Page", min_value=1, value=1)
try:
    data = api.runs(q=q, status=status, limit=PAGE, offset=(page - 1) * PAGE)
except ApiError as e:
    st.error(esc(e.message))
    st.stop()
st.caption(f"{data['total']} run(s)")
rows = [{"created": (r["created_at"] or "")[:16].replace("T", " "), "question": r["query"], "type": r["report_type"],
         "status": r["status"], "outcome": r["outcome"], "score": r["final_score"],
         "seconds": round(r["duration_ms"] / 1000) if r["duration_ms"] else None, "cost $": r["total_cost_usd"],
         "run_id": r["run_id"]} for r in data["items"]]
picked = st.dataframe(rows, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                      key="runs")
sel = picked.selection.rows if picked else []
if sel:
    rid = rows[sel[0]]["run_id"]
    b1, b2 = st.columns(2)
    if b1.button("Open", type="primary"):
        st.session_state.run_id = rid
        st.switch_page("views/research.py")
    if b2.button("Delete"):
        try:
            api.delete(rid)
            st.success("Deleted")
            st.rerun()
        except ApiError as e:
            st.error(esc(e.message))
