"""Dashboard on real data: helpers on the real demo run, the API client against the real app, and every page rendered
by Streamlit's AppTest on the seeded real run (no mocked responses, D-022)."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.main import create_app
from dashboard.api_client import ApiClient, ApiError
from dashboard.helpers import (
    citation_map,
    conflict_groups,
    critique_series,
    esc,
    loop_verdict,
    statements,
    timeline,
)
from scripts.seed_demo_data import SEED

from .conftest import make_settings

pytestmark = pytest.mark.usefixtures("seeded_run")
APP = str(Path(__file__).resolve().parents[2] / "dashboard" / "app.py")


@pytest.fixture(scope="module")
def api(seeded_run):
    s = make_settings()
    with TestClient(create_app(s)) as tc:
        yield ApiClient("http://testserver", s.api_key.get_secret_value(), http=tc), seeded_run


def test_esc_neutralises_markdown_links_images_and_html():
    hostile = "[click](http://evil) ![x](http://evil/x.png) <script>alert(1)</script> **bold**"
    out = esc(hostile)
    assert "\\[click\\]\\(http://evil\\)" in out and "\\<script\\>" in out and "\\*\\*bold\\*\\*" in out


def test_helpers_on_the_real_demo_run():
    t = json.loads(SEED.read_text(encoding="utf8"))["tables"]
    claims = [{**c, "evidence": []} for c in t["claims"]]
    groups = conflict_groups(claims)
    assert sum(len(g) for g in groups) == sum(c["status"] == "conflicting" for c in claims) >= 1
    crits = sorted(t["critiques"], key=lambda c: c["iteration"])
    series = critique_series({"revisions": [{"revision": c["iteration"], "critique": {
        "overall_score": float(c["overall_score"]), "passed": c["passed"], "hard_gate_failures": c["hard_gate_failures"],
        "feedback": c["feedback"]}} for c in crits]})
    assert loop_verdict(series) == "Passed at revision 2" and not series[0]["passed"]
    report = json.loads(json.dumps(t["reports"][0]))  # the stored final report row
    assert report  # shape checked through the API test below
    steps = [{"step_index": a["step_index"], "agent": a["agent"], "iteration": a["iteration"], "status": a["status"],
              "duration_ms": a.get("duration_ms"), "tokens_in": a.get("tokens_in"), "tokens_out": a.get("tokens_out")}
             for a in t["agent_traces"]]
    rows = timeline(steps)
    assert [r["agent"] for r in rows][:4] == ["retrieval", "verification", "synthesis", "critique"]
    assert not any(r["status"] == "pending" for r in rows)  # a finished run has nothing pending
    assert [r["agent"] for r in timeline(steps[:2]) if r["status"] == "pending"] == ["synthesis", "critique", "finalize"]


def test_api_client_reads_the_real_run_and_reports_errors_cleanly(api):
    c, rid = api
    run = c.run(rid)
    assert run["status"] == "completed" and run["report"]["title"]
    cmap = citation_map(c.sources(rid))
    cited = {ref for _, s in statements(run["report"]) for ref in s["citations"]}
    assert cited and cited <= set(cmap)  # every citation in the report opens an excerpt
    assert c.export(rid, "md").startswith(b"#") and c.export(rid, "docx")[:2] == b"PK"
    assert len(c.claims(rid)["claims"]) == 15 and c.revisions(rid)["selected_revision"] == 2
    assert c.health()["status"] in ("ok", "degraded") and "runs" in c.metrics()
    with pytest.raises(ApiError) as e:
        c.run("00000000-0000-0000-0000-000000000000")
    assert e.value.status == 404 and e.value.code == "NOT_FOUND"
    assert ApiClient("http://127.0.0.1:9", "k").health()["status"] == "unreachable"  # nothing listens on port 9


def run_app(api, page=None, **state):
    c, _ = api
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["client"] = c
    for k, v in state.items():
        at.session_state[k] = v
    at.run()
    if page:
        at.switch_page(page)
        at.run()
    assert not at.exception, at.exception
    return at


def test_the_seeded_run_renders_every_view(api):
    _, rid = api
    at = run_app(api, run_id=rid)
    text = " ".join(m.value for m in at.markdown)
    assert "Notion" in text and "Passed at revision 2" in text  # report and critique loop
    assert [t.label for t in at.tabs] == ["Report", "Conflicts", "Critique loop", "Claims", "Sources", "Timeline", "Export"]
    captions = " ".join(c.value for c in at.caption)
    assert "conflict(s)" in captions and "Supported by" in captions  # the conflicts view, side by side
    assert len(at.get("popover")) >= 10  # one popover per citation in the report
    assert len(at.get("download_button")) == 3


def test_every_page_renders(api):
    for page in ("views/research.py", "views/history.py", "views/documents.py", "views/metrics.py"):
        at = run_app(api, page)
        assert at.title[0].value in ("Research", "Run history", "Internal documents", "Metrics")
