"""Metrics (E9) from /metrics/summary. Benchmark numbers arrive with Phase 17."""
import streamlit as st

from dashboard.state import client

api = client()
st.title("Metrics")
rtype = st.selectbox("Report type", ["", "competitor_brief", "sales_call_prep", "regulatory_summary"])
m = api.metrics(report_type=rtype)
st.caption(f"{m['runs']} completed run(s). The development database also holds test runs, so these are not "
           "benchmark results (see docs/EVALUATION.md).")
c = st.columns(4)
c[0].metric("Avg seconds per report", m["avg_seconds_per_report"])
c[1].metric("Median seconds", m["p50_seconds"])
c[2].metric("First-pass rate", f"{m['first_pass_rate_pct']} %" if m["first_pass_rate_pct"] is not None else "n/a")
c[3].metric("Avg revisions", m["avg_iterations"])
c2 = st.columns(3)
c2[0].metric("Avg sources per report", m["avg_sources_per_report"])
c2[1].metric("Avg score lift from revising", m["avg_score_lift"])
c2[2].metric("Avg cost (USD)", m["avg_cost_usd"] if m["avg_cost_usd"] is not None else "n/a")
st.info("Benchmark table, manual-baseline speed-up and spot-check accuracy appear after the Phase 17 benchmark.")
