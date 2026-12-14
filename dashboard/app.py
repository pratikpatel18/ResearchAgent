"""Streamlit entry: `streamlit run dashboard/app.py` (the API must be running; it is the dashboard's only backend)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # Streamlit puts dashboard/ on the path, the pages import `dashboard.*`
    sys.path.insert(0, str(ROOT))

import streamlit as st

from dashboard.helpers import esc
from dashboard.state import client

st.set_page_config(page_title="Research Agent", layout="wide")
api = client()
with st.sidebar:
    h = api.health()
    vectors = (h.get("checks", {}).get("faiss") or {}).get("vectors", 0)
    st.caption(f"API {esc(h['status'])} · {vectors} document vectors")
    if h["status"] == "unreachable":
        st.error("The API is not running: start it with `uvicorn api.main:app` and reload.")

nav = st.navigation([st.Page("views/research.py", title="Research", default=True),
                     st.Page("views/history.py", title="History"),
                     st.Page("views/documents.py", title="Documents"),
                     st.Page("views/metrics.py", title="Metrics")])
nav.run()
