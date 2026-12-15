"""Repository functions. Added as each phase needs them; parameterised SQL only."""
import json
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from services.logging_setup import redact, redact_json


async def create_run(
    s: AsyncSession, query: str, report_type: str = "competitor_brief",
    config: dict | None = None, max_iterations: int = 3, api_key_id: uuid.UUID | None = None,
    idempotency_key: str | None = None, request_hash: str | None = None, metadata: dict | None = None,
) -> uuid.UUID:
    row = await s.execute(
        text(
            "INSERT INTO research_runs (query, report_type, config, max_iterations, api_key_id, idempotency_key, "
            "request_hash, metadata) VALUES (:q, CAST(:rt AS report_type), CAST(:cfg AS jsonb), :mi, :ak, :ik, :rh, "
            "CAST(:md AS jsonb)) RETURNING id"
        ),
        {"q": query, "rt": report_type, "cfg": json.dumps(config or {}), "mi": max_iterations, "ak": api_key_id,
         "ik": idempotency_key, "rh": request_hash, "md": json.dumps(metadata or {})},
    )
    await s.commit()
    return row.scalar_one()


async def get_run(s: AsyncSession, run_id: uuid.UUID) -> dict | None:
    row = (await s.execute(text("SELECT * FROM research_runs WHERE id = :id"), {"id": run_id})).mappings().first()
    return dict(row) if row else None


async def update_run_status(
    s: AsyncSession, run_id: uuid.UUID, status: str, outcome: str | None = None,
    error_code: str | None = None, error_message: str | None = None,
) -> None:
    await s.execute(
        text(
            "UPDATE research_runs SET status = CAST(:st AS run_status), outcome = CAST(:oc AS run_outcome), "
            "error_code = :ec, error_message = :em, "
            "started_at = CASE WHEN :st = 'running' THEN now() ELSE started_at END, "
            "completed_at = CASE WHEN :st IN ('completed','failed','cancelled') THEN now() ELSE completed_at END "
            "WHERE id = :id"
        ),
        {"id": run_id, "st": status, "oc": outcome, "ec": error_code, "em": error_message},
    )
    await s.commit()


# ---- agent steps, events, evidence (added in Phase 3) ----
async def is_cancel_requested(s: AsyncSession, run_id: uuid.UUID) -> bool:
    r = await s.execute(text("SELECT cancel_requested FROM research_runs WHERE id = :id"), {"id": run_id})
    return bool(r.scalar_one_or_none())


async def open_trace(
    s: AsyncSession, run_id: uuid.UUID, step_index: int, agent: str, iteration: int,
    prompt_version: str | None, input_summary: dict,
) -> int:
    r = await s.execute(
        text(
            "INSERT INTO agent_traces (run_id, step_index, agent, iteration, prompt_version, input_summary) "
            "VALUES (:r, :si, CAST(:a AS agent_name), :it, :pv, CAST(:inp AS jsonb)) RETURNING id"
        ),
        {"r": run_id, "si": step_index, "a": agent, "it": iteration, "pv": prompt_version,
         "inp": json.dumps(input_summary, default=str)},
    )
    await s.commit()
    return r.scalar_one()


async def close_trace(
    s: AsyncSession, trace_id: int, status: str, output_summary: dict, tool_calls: list,
    tokens_in: int, tokens_out: int, cost_usd: float, error: str | None = None,
) -> int:
    """Returns duration_ms."""
    r = await s.execute(
        text(
            "UPDATE agent_traces SET status = CAST(:st AS step_status), output_summary = CAST(:o AS jsonb), "
            "tool_calls = CAST(:tc AS jsonb), tokens_in = :ti, tokens_out = :to_, cost_usd = :c, error = :e, "
            "ended_at = now(), duration_ms = (extract(epoch FROM (now() - started_at)) * 1000)::int "
            "WHERE id = :id RETURNING duration_ms"
        ),
        {"id": trace_id, "st": status, "o": json.dumps(output_summary, default=str),
         "tc": json.dumps(tool_calls, default=str), "ti": tokens_in, "to_": tokens_out, "c": cost_usd,
         "e": redact(error) if error else error},
    )
    await s.commit()
    return int(r.scalar_one())


async def insert_event(s: AsyncSession, run_id: uuid.UUID, event: str, data: dict) -> int:
    """Persist an event with the next per-run seq (advisory lock: parallel sub-queries emit concurrently)."""
    await s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": str(run_id)})
    r = await s.execute(
        text(
            "INSERT INTO run_events (run_id, seq, event, data) SELECT :r, COALESCE(MAX(seq), 0) + 1, :e, "
            "CAST(:d AS jsonb) FROM run_events WHERE run_id = :r RETURNING seq"
        ),
        {"r": run_id, "e": event, "d": redact_json(json.dumps(data, default=str))},
    )
    await s.commit()
    return int(r.scalar_one())


async def set_sub_queries(s: AsyncSession, run_id: uuid.UUID, sub_queries: list[str]) -> None:
    await s.execute(text("UPDATE research_runs SET sub_queries = CAST(:q AS jsonb) WHERE id = :id"),
                    {"id": run_id, "q": json.dumps(sub_queries)})
    await s.commit()


async def fetch_internal_chunks(s: AsyncSession, faiss_ids: list[int]) -> list[dict]:
    """Persistent internal chunks (run_id IS NULL) for FAISS hits, from active documents only."""
    if not faiss_ids:
        return []
    rows = (await s.execute(
        text(
            "SELECT c.id AS chunk_id, c.faiss_id, c.chunk_index, c.text, c.token_count, c.char_start, c.char_end, "
            "d.id AS document_id, d.title, d.content_hash AS doc_hash, d.ingested_at "
            "FROM source_chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE c.run_id IS NULL AND c.faiss_id = ANY(:ids) AND d.is_active AND d.deleted_at IS NULL"
        ),
        {"ids": faiss_ids},
    )).mappings().all()
    return [dict(r) for r in rows]


async def insert_source(s: AsyncSession, run_id: uuid.UUID, f: dict) -> uuid.UUID:
    r = await s.execute(
        text(
            "INSERT INTO sources (run_id, source_ref, origin, document_id, url, title, domain, publisher_group, "
            "published_at, content_hash, duplicate_of, reliability_score, sub_query_index) VALUES "
            "(:run_id, :source_ref, CAST(:origin AS source_origin), :document_id, :url, :title, :domain, "
            ":publisher_group, :published_at, :content_hash, :duplicate_of, :reliability_score, :sub_query_index) "
            "RETURNING id"
        ),
        {"run_id": run_id, **f},
    )
    return r.scalar_one()


async def insert_chunk(s: AsyncSession, run_id: uuid.UUID, f: dict) -> uuid.UUID:
    r = await s.execute(
        text(
            "INSERT INTO source_chunks (run_id, source_id, chunk_ref, origin_chunk_id, chunk_index, text, "
            "token_count, char_start, char_end, embedding_model, retrieval_score, sub_query_index) VALUES "
            "(:run_id, :source_id, :chunk_ref, :origin_chunk_id, :chunk_index, :text, :token_count, :char_start, "
            ":char_end, :embedding_model, :retrieval_score, :sub_query_index) RETURNING id"
        ),
        {"run_id": run_id, **f},
    )
    return r.scalar_one()


async def insert_claim(s: AsyncSession, run_id: uuid.UUID, f: dict) -> uuid.UUID:
    r = await s.execute(
        text(
            "INSERT INTO claims (run_id, claim_ref, cluster_id, text, subject, predicate, value, unit, time_period, "
            "sub_query_index, status, confidence, independent_source_count, conflict_group_id, rationale) VALUES "
            "(:run_id, :claim_ref, :cluster_id, :text, :subject, :predicate, :value, :unit, :time_period, "
            ":sub_query_index, CAST(:status AS claim_status), :confidence, :independent_source_count, "
            ":conflict_group_id, :rationale) RETURNING id"
        ),
        {"run_id": run_id, **f},
    )
    return r.scalar_one()


async def insert_evidence(s: AsyncSession, claim_id: uuid.UUID, f: dict) -> None:
    await s.execute(
        text(
            "INSERT INTO claim_evidence (claim_id, chunk_id, stance, extracted_value, similarity, strength, excerpt) "
            "VALUES (:claim_id, :chunk_id, CAST(:stance AS evidence_stance), :extracted_value, :similarity, "
            ":strength, :excerpt) ON CONFLICT (claim_id, chunk_id) DO NOTHING"
        ),
        {"claim_id": claim_id, **f},
    )


async def insert_revision(s: AsyncSession, run_id: uuid.UUID, revision: int, content: dict, markdown: str,
                          changes: list) -> uuid.UUID:
    r = await s.execute(
        text("INSERT INTO report_revisions (run_id, revision, content, markdown, changes_made) VALUES "
             "(:r, :rev, CAST(:c AS jsonb), :md, CAST(:ch AS jsonb)) RETURNING id"),
        {"r": run_id, "rev": revision, "c": json.dumps(content), "md": markdown, "ch": json.dumps(changes)})
    return r.scalar_one()


async def insert_report_citation(s: AsyncSession, revision_id: uuid.UUID, section_key: str, idx: int,
                                 claim_id: uuid.UUID | None, chunk_id: uuid.UUID) -> None:
    await s.execute(
        text("INSERT INTO report_citations (revision_id, section_key, statement_idx, claim_id, chunk_id) VALUES "
             "(:rv, :k, :i, :cl, :ch) ON CONFLICT DO NOTHING"),
        {"rv": revision_id, "k": section_key, "i": idx, "cl": claim_id, "ch": chunk_id})


async def insert_critique(s: AsyncSession, run_id: uuid.UUID, revision_id: uuid.UUID, c: dict) -> None:
    sc = c["scores"]
    await s.execute(
        text("INSERT INTO critiques (run_id, revision_id, iteration, score_factual_grounding, score_completeness, "
             "score_source_coverage, score_confidence_calibration, score_clarity, overall_score, pass_threshold, "
             "hard_gate_failures, passed, feedback, citation_check) VALUES (:r, :rv, :it, :g, :c, :s, :cc, :cl, :o, :t, "
             "CAST(:hg AS jsonb), :p, CAST(:fb AS jsonb), CAST(:ck AS jsonb))"),
        {"r": run_id, "rv": revision_id, "it": c["iteration"], "g": sc["factual_grounding"], "c": sc["completeness"],
         "s": sc["source_coverage"], "cc": sc["confidence_calibration"], "cl": sc["clarity"], "o": c["overall_score"],
         "t": c["pass_threshold"], "hg": json.dumps(c["hard_gate_failures"]), "p": c["passed"],
         "fb": json.dumps(c["feedback"]), "ck": json.dumps(c["citation_check"], default=str)})


# ---- finalize (Phase 8) ----
async def max_step(s: AsyncSession, run_id: uuid.UUID) -> int:
    r = await s.execute(text("SELECT COALESCE(MAX(step_index), 0) FROM agent_traces WHERE run_id = :r"), {"r": run_id})
    return int(r.scalar_one())


async def close_dangling_traces(s: AsyncSession, run_id: uuid.UUID, reason: str) -> int:
    """A node cancelled mid-flight (timeout) never closed its trace; mark it failed so the trace is not left 'running'."""
    r = await s.execute(
        text("UPDATE agent_traces SET status = 'failed', error = :e, ended_at = now(), "
             "duration_ms = (extract(epoch FROM (now() - started_at)) * 1000)::int "
             "WHERE run_id = :r AND status = 'running' AND agent <> 'finalize'"), {"r": run_id, "e": reason})
    await s.commit()
    return int(r.rowcount or 0)  # type: ignore[attr-defined]


async def insert_report(s: AsyncSession, run_id: uuid.UUID, revision_id: uuid.UUID, report: dict, markdown: str,
                        score: float, outcome: str) -> uuid.UUID:
    r = await s.execute(
        text("INSERT INTO reports (run_id, revision_id, title, content, markdown, overall_score, outcome) VALUES "
             "(:r, :v, :t, CAST(:c AS jsonb), :m, :s, CAST(:o AS run_outcome)) RETURNING id"),
        {"r": run_id, "v": revision_id, "t": report["title"], "c": json.dumps(report, default=str), "m": markdown,
         "s": score, "o": outcome})
    await s.commit()
    return r.scalar_one()


async def finish_run(s: AsyncSession, run_id: uuid.UUID, status: str, outcome: str, *, error_code: str | None,
                     error_message: str | None, final_score: float | None, passed: bool | None, iterations: int,
                     warnings: list, tokens_in: int, tokens_out: int, cost_usd: float) -> None:
    await s.execute(
        text("UPDATE research_runs SET status = CAST(:st AS run_status), outcome = CAST(:oc AS run_outcome), "
             "error_code = :ec, error_message = :em, final_score = :fs, passed_critique = :p, iterations_used = :it, "
             "warnings = CAST(:w AS jsonb), total_input_tokens = :ti, total_output_tokens = :to_, total_cost_usd = :c, "
             "completed_at = now(), "
             "duration_ms = CASE WHEN started_at IS NULL THEN NULL "
             "ELSE (extract(epoch FROM (now() - started_at)) * 1000)::int END WHERE id = :id"),
        {"id": run_id, "st": status, "oc": outcome, "ec": error_code, "em": redact(error_message) if error_message else error_message, "fs": final_score,
         "p": passed, "it": iterations, "w": redact_json(json.dumps(warnings, default=str)), "ti": tokens_in, "to_": tokens_out,
         "c": cost_usd})
    await s.commit()
