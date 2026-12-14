"""One run: live timeline while it works, then report, conflicts, critique loop, claims, sources and export."""
import json
from typing import Any

import streamlit as st

from dashboard.api_client import ApiClient, ApiError
from dashboard.components import conflicts_view, report_view, trace_view
from dashboard.helpers import STATUS_COLOUR, citation_map, critique_series, esc, loop_verdict

FINISHED = ("completed", "failed", "cancelled")


def header(run: dict[str, Any]) -> None:
    st.markdown(f"### {esc(run['query'])}")
    m = run.get("metrics") or {}
    cols = st.columns(5)
    cols[0].metric("Status", f"{run['status']}" + (f" / {run['outcome']}" if run.get("outcome") else ""))
    cols[1].metric("Score", f"{run['final_score']:.3f}" if run.get("final_score") is not None else "n/a")
    cols[2].metric("Revisions", run.get("iterations_used") or 0)
    cols[3].metric("Duration", f"{m['duration_ms'] / 1000:.0f} s" if m.get("duration_ms") else "n/a")
    cols[4].metric("Cost", f"${m.get('total_cost_usd', 0):.4f}")
    if run.get("error"):
        st.error(f"{esc(run['error'].get('code'))}: {esc(run['error'].get('message'))}")


@st.fragment(run_every=2)
def live(api: ApiClient, rid: str) -> None:
    """Polls /trace every 2 s (D-014) until the run finishes, then reloads the page to show the results."""
    run = api.run(rid)
    steps = api.trace(rid)["steps"]
    st.caption(f"Live: {run['status']} · refreshing every 2 s")
    trace_view.render(steps)
    if run["status"] in FINISHED:
        st.rerun()
    if st.button("Cancel this run", key="cancel"):
        api.cancel(rid)
        st.toast("Cancel requested: the run stops within 30 s")


def critique(revs: dict[str, Any]) -> None:
    series = critique_series(revs)
    st.markdown(f"**{loop_verdict(series)}**")
    if not series:
        return
    st.bar_chart({f"revision {s['revision']}": s["score"] for s in series}, y_label="critique score")
    for r in revs["revisions"]:
        c = r.get("critique")
        if not c:
            continue
        verdict = ":green-badge[passed]" if c["passed"] else ":red-badge[failed]"
        with st.expander(f"Revision {r['revision']}: score {c['overall_score']:.3f}", expanded=not c["passed"]):
            st.markdown(f"{verdict} hard-gate failures: {esc(', '.join(c['hard_gate_failures']) or 'none')}")
            st.dataframe([{"criterion": k, "score": v} for k, v in c["scores"].items()], hide_index=True)
            for f in c.get("feedback") or []:
                st.markdown(f"- **{esc(f['severity'])}** `{esc(f['section_key'])}`: {esc(f['instruction'])}")
            for ch in r.get("changes_made") or []:
                st.markdown(f"- change for item {ch.get('feedback_idx')}: {esc(ch.get('action'))} {esc(ch.get('reason') or '')}")


def claims_tab(api: ApiClient, rid: str, claims: list[dict[str, Any]]) -> None:
    st.dataframe([{"ref": c["claim_ref"], "status": c["status"], "confidence": round(c["confidence"], 3),
                   "sources": c["independent_source_count"], "claim": c["text"]} for c in claims],
                 hide_index=True, width="stretch")
    st.markdown("**Spot-check a claim** (E10): is it grounded in its cited passages?")
    with st.form("label"):
        ref = st.selectbox("Claim", [c["claim_ref"] for c in claims])
        grounded = st.radio("Grounded?", ["grounded", "not grounded"], horizontal=True) == "grounded"
        etype = st.selectbox("If not, why", ["", "false_verified", "false_conflict", "wrong_chunk", "other"])
        notes = st.text_input("Notes")
        if st.form_submit_button("Save label"):
            api.label(rid, ref, grounded, etype or None, notes or None)
            st.success(f"Saved: {ref} {'grounded' if grounded else 'not grounded'}")


def sources_tab(sources: dict[str, Any]) -> None:
    st.dataframe([{"ref": s["source_ref"], "origin": s["origin"], "domain": s["domain"], "title": s["title"],
                   "reliability": s["reliability_score"], "cited": s["cited_in_final"], "url": s.get("url")}
                  for s in sources["sources"]], hide_index=True, width="stretch",
                 column_config={"url": st.column_config.LinkColumn("url")})


def export(api: ApiClient, rid: str, run: dict[str, Any]) -> None:
    cols = st.columns(3)
    cols[0].download_button("Markdown", api.export(rid, "md"), f"report-{rid[:8]}.md", "text/markdown")
    cols[1].download_button("Word (DOCX)", api.export(rid, "docx"), f"report-{rid[:8]}.docx",
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    cols[2].download_button("JSON", json.dumps(run, indent=1, ensure_ascii=False), f"report-{rid[:8]}.json",
                            "application/json")


def render(api: ApiClient, rid: str) -> None:
    try:
        run = api.run(rid)
    except ApiError as e:
        st.error(f"Could not load run {esc(rid)}: {esc(e.message)}")
        return
    header(run)
    if run["status"] not in FINISHED:
        live(api, rid)
        return
    summary = (run.get("metrics") or {}).get("claims_by_status") or {}
    if summary:
        st.markdown(" ".join(f":{STATUS_COLOUR.get(k, 'gray')}-badge[{n} {k.replace('_', ' ')}]" for k, n in summary.items()))
    tabs = st.tabs(["Report", "Conflicts", "Critique loop", "Claims", "Sources", "Timeline", "Export"])
    claims = api.claims(rid)["claims"]
    sources = api.sources(rid)
    with tabs[0]:
        if run.get("report"):
            report_view.render(run["report"], citation_map(sources))
        else:
            st.info("This run has no report.")
    with tabs[1]:
        conflicts_view.render(claims)
    with tabs[2]:
        critique(api.revisions(rid))
    with tabs[3]:
        claims_tab(api, rid, claims)
    with tabs[4]:
        sources_tab(sources)
    with tabs[5]:
        trace_view.render(api.trace(rid)["steps"])
    with tabs[6]:
        if run.get("report"):
            export(api, rid, run)
        else:
            st.info("Nothing to export: this run has no report.")
