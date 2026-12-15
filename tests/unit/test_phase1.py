import json
import logging

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError

from config import Settings
from schemas.report_schema import (
    CitedStatement,
    ConflictNote,
    FeedbackItem,
    Report,
    SynthesisOutput,
)
from services import trace_service
from services.logging_setup import JsonFormatter, redact, run_id_var, setup_logging


# ---------- config ----------
def test_missing_required_env_names_variable(monkeypatch):
    for v in ("GEMINI_API_KEY", "TAVILY_API_KEY", "POSTGRES_PASSWORD", "API_KEY"):
        monkeypatch.delenv(v, raising=False)
    with pytest.raises(ValidationError) as e:
        Settings(_env_file=None)
    msg = str(e.value).lower()
    assert "tavily_api_key" in msg and "postgres_password" in msg  # the LLM key is optional: it depends on LLM_PROVIDER


def test_defaults_match_spec(monkeypatch):
    for k in ("GEMINI_API_KEY", "TAVILY_API_KEY", "POSTGRES_PASSWORD", "API_KEY"):
        monkeypatch.setenv(k, "x")
    s = Settings(_env_file=None)
    assert (s.chunk_size_tokens, s.chunk_overlap_tokens, s.max_claim_clusters) == (250, 40, 25)
    assert s.min_score_gain == 0.01 and s.max_queued_runs == 5


# ---------- schemas ----------
def stmt(**kw):
    base = {"text": "Acme Pro costs $59 per month.", "citations": ["S1-C1"], "claim_refs": ["K1"],
            "confidence_label": "verified"}
    return CitedStatement(**{**base, **kw})


def test_statement_without_citations_invalid():
    with pytest.raises(ValidationError):
        stmt(citations=[])


def test_statement_without_claim_refs_invalid():
    with pytest.raises(ValidationError):
        stmt(claim_refs=[])


@pytest.mark.parametrize("bad", ["S3C2", "S3-C", "3-C2", "s3-c2"])
def test_bad_citation_format_invalid(bad):
    with pytest.raises(ValidationError):
        stmt(citations=[bad])


def test_bad_claim_ref_invalid():
    with pytest.raises(ValidationError):
        stmt(claim_refs=["S1-C1"])


def test_conflict_note_needs_two_positions():
    with pytest.raises(ValidationError):
        ConflictNote(topic="t", positions=[stmt()])
    ConflictNote(topic="t", positions=[stmt(), stmt(claim_refs=["K2"])])


def test_feedback_instruction_min_length():
    with pytest.raises(ValidationError):
        FeedbackItem(section_key="a", issue="b", severity="major", instruction="too short")


def make_report():
    sec = {"key": "findings:Acme", "title": "Acme", "statements": [stmt().model_dump()],
           "table": [{"competitor": {"value": "Acme", "citations": []}, "price": {"value": "$59", "citations": ["S1-C1"]}}]}
    return {
        "title": "T", "query": "q query", "report_type": "competitor_brief",
        "executive_summary": {**sec, "key": "executive_summary"}, "sections": [sec],
        "confidence_notes": {"conflicts": [], "low_confidence": [], "limitations": ["none"]},
        "sources": [{"source_ref": "S1", "title": "Tech Daily", "url": "https://techdaily.example/a",
                     "domain": "techdaily.example", "origin": "web", "retrieved_at": "2026-12-12T00:00:00Z"}],
        "generated_at": "2026-12-12T00:00:00Z",
    }


def test_report_roundtrip():
    r = Report.model_validate(make_report())
    again = Report.model_validate_json(r.model_dump_json())
    assert again == r
    assert json.loads(r.model_dump_json()) == json.loads(again.model_dump_json())
    SynthesisOutput(report=r)


def test_report_requires_sources_and_sections():
    d = make_report()
    d["sources"] = []
    with pytest.raises(ValidationError):
        Report.model_validate(d)


# ---------- logging ----------
def test_fake_api_key_never_in_logs():
    secrets = ["AIzaSyA1234567890abcdefghijklmnop", "tvly-abcdefgh12345678", "sk-abcdefghijklmnop"]
    rec = logging.LogRecord("t", logging.INFO, "f", 1, "calling with key %s and api_key=%s", (secrets[0], secrets[1]), None)
    out = JsonFormatter().format(rec)
    for s in secrets[:2]:
        assert s not in out
    assert secrets[2] not in redact(f"token {secrets[2]}")


def test_groq_key_and_a_query_string_key_are_redacted_also_in_uvicorn_access_logs():
    groq = "gsk_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0"
    assert groq not in redact(f"401 for {groq}")
    setup_logging("INFO")
    setup_logging("INFO")  # idempotent: one JSON handler, one filter
    assert sum(isinstance(h.formatter, JsonFormatter) for h in logging.getLogger().handlers) == 1
    from uvicorn.logging import AccessFormatter

    access = logging.getLogger("uvicorn.access")
    rec = access.makeRecord("uvicorn.access", logging.INFO, "f", 1, '%s - "%s %s HTTP/%s" %d',  # uvicorn's own shape
                            ("127.0.0.1:5000", "GET", "/research/x/stream?api_key=very-secret-value", "1.1", 200), None)
    assert all(f.filter(rec) for f in access.filters)
    line = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False).format(rec)
    assert "very-secret-value" not in line and "/research/x/stream" in line and "200" in line


def test_run_id_in_log_and_password_redacted():
    run_id_var.set("run-123")
    rec = logging.LogRecord("t", logging.INFO, "f", 1, "password=hunter2 ok", (), None)
    data = json.loads(JsonFormatter().format(rec))
    assert data["run_id"] == "run-123" and "hunter2" not in data["msg"]


# ---------- DB (needs docker-compose.dev.yml postgres) ----------
async def test_run_insert_and_read_back(session):
    rid = await trace_service.create_run(session, "Compare SaaS pricing", config={"a": 1})
    run = await trace_service.get_run(session, rid)
    assert run["status"] == "queued" and run["query"] == "Compare SaaS pricing" and run["config"] == {"a": 1}
    await trace_service.update_run_status(session, rid, "running")
    assert (await trace_service.get_run(session, rid))["started_at"] is not None


async def test_finished_without_outcome_rejected(session):
    rid = await trace_service.create_run(session, "Compare SaaS pricing")
    with pytest.raises(DBAPIError):
        await trace_service.update_run_status(session, rid, "completed", outcome=None)
    await session.rollback()
    await trace_service.update_run_status(session, rid, "completed", outcome="passed")
    assert (await trace_service.get_run(session, rid))["completed_at"] is not None


async def test_short_query_rejected(session):
    with pytest.raises(DBAPIError):
        await trace_service.create_run(session, "abc")
    await session.rollback()
