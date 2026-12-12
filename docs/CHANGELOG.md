# CHANGELOG.md: Documentation changes

## v1.1 (2026-12-12): spec gaps closed before Phase 3

**New documents**
- `WALKTHROUGH.md`: one query traced through every stage; source of golden fixtures, few-shot examples and the demo seed.
- `PROMPTS.md`: v0.1 drafts for decompose, extract, judge, synthesize, critique and repair.
- `REPORT_TEMPLATES.md`: section keys per `report_type`, empty-section rule, coverage ratio.
- `DECISIONS.md`: decision records D-001 to D-015.
- `CHANGELOG.md`: this file.

**AGENTS.md** (rewritten): chunking 250/40 with the embedding tokenizer · Tavily `raw_content`, snippet-only fallback · internal chunks copied into runs · value normalisation (currency, billing period, percent vs points) · time-period-aware clustering · canonical claims with `K#` refs · batched judging with `strength` · defined `mean_entailment` · reliability prior in `config/reliability.yaml` · HG1 redefined for free text, HG5 paraphrase-aware, new HG6/HG7, coverage and regression checks · `SynthesisOutput`, `ChangeItem`, `TableCell`, `claim_refs` · LLM output schemas (§10.1) · CPU work via `asyncio.to_thread` · SDK pinning and structured output.

**PROJECT_SPECS.md:** G2 reworded · new config vars (`MIN_SCORE_GAIN`, `MAX_QUEUED_RUNS`, `MAX_CLAIMS`, `EXTRACT_CHUNKS_PER_CALL`, `MAX_CLAIM_CLUSTERS`, `JUDGE_CLUSTERS_PER_CALL`, `HF_HOME`) · chunk defaults · HG6/HG7 · call estimate · risks R11/R12 · glossary (`K7`, canonical claim).

**ARCHITECTURE.md:** no-progress guard · append reducers · finalize with no draft · CPU, DB, FAISS-lock and queueing rows · persisted events · retrieval rows (chunk size, web content, internal copies).

**DATABASE.md:** `run_events` table · `request_hash` · `origin_chunk_id` · `cluster_id` · `claim_evidence.strength` · partial unique index on `documents.content_hash` · reliability default 0.40 · `max_iterations` 1–5 · `K#` refs · seed now loads the golden example.

**API.md:** `IDEMPOTENCY_CONFLICT` · queue limits · in-memory rate limiter note · `claim_refs` in citations and statements · `strength` in evidence · SSE ids from `run_events` · dashboard polling.

**DEPLOYMENT.md:** new env vars · `HF_HOME=/data/hf_cache` for the non-root user · CPU-only torch · single worker · CI `EMBEDDING_BACKEND=hash` · two troubleshooting rows · SDK pinning.

**FEATURES.md, TESTING.md, TODO.md, SECURITYCHECK.md, STRUCTURE.md, EVALUATION.md, EXTENSIONS.md, README.md:** aligned with the above. TODO adds **Phase 2.5 (spec sync)** and a realistic ~11-week timeline. EVALUATION adds Wilson intervals and per-status grounding. SECURITYCHECK adds T15 (event-loop starvation).

## v1.0
Initial documentation set.
