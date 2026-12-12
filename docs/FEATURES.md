# FEATURES.md: Feature catalogue

> v1.1 · Every feature has an ID, priority and acceptance criteria. Priorities: 🟥 **P0 MVP** · 🟧 **P1 V1** · 🟨 **P2 V1.5** · 🟦 **P3 V2** · ⚪ **Optional** (see [EXTENSIONS.md](EXTENSIONS.md)).

## A. Core pipeline (agents)

| ID | P | Feature | Acceptance criteria |
|---|---|---|---|
| A1 | 🟥 | Query decomposition | "Top 3 competitors" → ≥ 3 sub-queries; validated `list[str]`; junk → original query; never > `MAX_SUBQUERIES`; saved in `research_runs.sub_queries` |
| A2 | 🟥 | Multi-source retrieval | Web + FAISS per sub-query (unless disabled); `S#-C#` IDs; 5–10 chunks kept per sub-query; sub-queries run concurrently |
| A3 | 🟥 | Dedupe and diversity | Same `content_hash` stored once; cosine > 0.95 marked `duplicate_of`; < 2 domains → warning `low_source_diversity` |
| A4 | 🟥 | Atomic claim extraction | "raised 15% and added a tier" → 2 claims; each links to its chunk; untraceable claims discarded; one **canonical** claim (`K#`) per cluster, other extractions become its evidence |
| A5 | 🟥 | Cross-source verification | 2 independent agree → `verified`; 1 → `low_confidence`; same-domain or syndicated copies count once; ±2 % numeric tolerance after unit/currency/billing-period normalisation; different time periods are **not** a conflict; no evidence → `unsupported` |
| A6 | 🟥 | Conflict detection | 15 % vs 10 % → both `conflicting`, same `conflict_group_id`, confidence ≤ 0.40; report shows both (HG3) |
| A7 | 🟧 | Confidence scoring | Formula as documented; unit-tested; visible in API and UI |
| A8 | 🟥 | Structured synthesis | Schema-valid (one repair retry); every statement cited; low-confidence hedged; unsupported never appears; template per `report_type` |
| A9 | 🟥 | Targeted revision | Every feedback item addressed or rejected with reason in `changes_made`; passed gates don't regress (checked in code: a gate that passed in n−1 and fails in n becomes critical feedback); prior drafts kept |
| A10 | 🟥 | Rubric critique | Weights 0.35/0.25/0.20/0.10/0.10; pass = score ≥ threshold **and** all gates; feedback has `section_key` + concrete instruction |
| A11 | 🟥 | Deterministic pre-checks | Fake ID → HG2; uncited fact in free text → HG1; missing conflict → HG3; invalid schema → HG4; unsupported leak (incl. paraphrase) → HG5; citation outside the claim's evidence → HG6; label ≠ claim status → HG7; section/sub-query coverage computed in code |
| A12 | 🟥 | Loop control | Ends on pass or cap (3); selects best revision (gates first, then score); early stop when a revision improves the score by less than `MIN_SCORE_GAIN` (0.01); `best_effort` flag |
| A13 | 🟧 | Budget and timeout guards | Over `RUN_MAX_COST_USD` → finalise best-so-far with `BUDGET_EXCEEDED`; over `RUN_TIMEOUT_SECONDS` → `TIMEOUT` |
| A14 | 🟧 | Report-type templates | Three section sets; same graph, no branching code |

## B. Tools

| ID | P | Feature | Acceptance criteria |
|---|---|---|---|
| B1 | 🟥 | Web search | Tavily primary, SerpAPI fallback on error/429; normalised `WebResult`; include/exclude domains; 15 s timeout, 3 retries; unsafe URLs filtered; Tavily `raw_content` used when present; SerpAPI results are snippet-only (warning) |
| B2 | 🟥 | FAISS retriever | build/add/search/save/load; cosine via normalised inner product; similarity floor; survives restart; startup consistency check |
| B3 | 🟥 | Citation checker | IDs exist; support by similarity or numeric/entity overlap; lists uncited statements; pure function, fully unit-tested |
| B4 | 🟥 | Chunker | 250/40 tokens counted with the embedding tokenizer (fits MiniLM's 256 limit), sentence-aware, char offsets preserved |
| B5 | 🟥 | URL safety / domains | Rejects non-http(s), private/loopback/link-local/metadata IPs; `registrable_domain` handles `.co.uk`; YAML publisher groups |
| B6 | 🟧 | Output validator + repair | Pydantic on every agent output; one repair retry with the error text; second failure raises a typed error |
| B7 | 🟨 | Search cache | Key = hash(normalised sub-query + date); TTL 24 h; cache hits traced; configurable off |

## C. Report output

| ID | P | Feature | Acceptance criteria |
|---|---|---|---|
| C1 | 🟥 | Inline citations | `[S3-C2]` format; multiple per statement; resolvable to chunk, title, URL |
| C2 | 🟥 | Executive summary + sections | Always present; summary ≤ 150 words |
| C3 | 🟥 | Confidence Notes | Every conflict (both sides) and included low-confidence claim; limitations list (retrieval date, coverage caveats) |
| C4 | 🟥 | Sources section | Every cited source with title, URL, domain, dates; no uncited source listed as cited |
| C5 | 🟥 | Citation map | Persisted in `report_citations`; `/citations`; sentence → chunk → URL in ≤ 2 clicks |
| C6 | 🟧 | Pricing comparison table | When ≥ 2 competitors have numeric pricing claims; cells are `{value, citations}` |
| C7 | 🟧 | Export | JSON, Markdown, DOCX keep citations and Sources |
| C8 | 🟨 | Revision history view | All drafts and critique scores; diff between revisions |

## D. API and integration

| ID | P | Feature | Acceptance criteria |
|---|---|---|---|
| D1 | 🟥 | `POST /research` async | 202 + `run_id` + links in < 500 ms; validates 5–2000 chars; honours options with server caps |
| D2 | 🟥 | Run status + report | Shows live `current_agent`; embeds final report |
| D3 | 🟥 | Trace endpoint | Ordered steps with timings/tokens; `since_step` |
| D4 | 🟧 | Claims / sources / citations / revisions | Filterable; evidence included |
| D5 | 🟧 | Report export | `json|md|docx`; 409 if unfinished |
| D6 | 🟥 | Cancel and delete | Cancel at next step boundary; delete cascades |
| D7 | 🟧 | SSE streaming | Replay on connect, heartbeat, `Last-Event-ID`; event ids from `run_events.seq` (survive restart) |
| D8 | 🟥 | API-key auth | Hashed storage; revoked keys rejected |
| D9 | 🟧 | Rate limiting | Per-key limit, headers, 429 + `Retry-After` |
| D10 | 🟨 | Idempotency key | Same key in 24 h returns the original run; different body → 409 `IDEMPOTENCY_CONFLICT` |
| D11 | 🟥 | Error envelope | Uniform shape with `request_id` |
| D12 | 🟦 | Completion webhook | `callback_url`, HMAC signature, retries |

## E. Dashboard (Streamlit)

| ID | P | Feature | Acceptance criteria |
|---|---|---|---|
| E1 | 🟧 | Query form | Text area, report type, advanced options (loops, threshold, KB on/off) |
| E2 | 🟧 | Live timeline | Pending → running → done with durations, via polling `/trace?since_step` every 2 s (SSE optional) |
| E3 | 🟧 | Per-agent expanders | Sub-queries/sources; claim counts; draft preview; critique scores and feedback |
| E4 | 🟧 | Report viewer | Clickable `[S3-C2]` popover with excerpt, title, link |
| E5 | 🟧 | Confidence & conflict view | Colour-coded claims; conflicts side-by-side with sources |
| E6 | 🟧 | Critique loop chart | Score per iteration; gate failures; "passed at iteration N" or "best-effort" |
| E7 | 🟧 | Run history | Table with status, score, duration, cost; open/delete |
| E8 | 🟨 | Export buttons | MD / DOCX / JSON |
| E9 | 🟨 | Metrics page | Charts from `/metrics/summary`; benchmark table |
| E10 | 🟨 | Spot-check labelling | Mark a claim grounded / not grounded from the claims table (writes `claim_labels`) |

## F. Knowledge base

| ID | P | Feature | Acceptance criteria |
|---|---|---|---|
| F1 | 🟥 | Ingest `.txt/.md` | Chunk → embed → index → persist; duplicate hash rejected |
| F2 | 🟧 | PDF and DOCX ingestion | Text PDFs and DOCX; scanned PDFs rejected with a clear error |
| F3 | 🟧 | Document management | List, view, delete (with reindex) |
| F4 | 🟨 | Dashboard upload page | Upload, list, delete |
| F5 | 🟨 | Auto-index prior reports | Optional: `passed` reports join the KB |

## G. Observability and evaluation

| ID | P | Feature | Acceptance criteria |
|---|---|---|---|
| G1 | 🟥 | Persisted traces | Every step: timing, tokens, summaries, tool calls |
| G2 | 🟥 | LLM call ledger | Each call recorded; run totals equal the ledger sum |
| G3 | 🟥 | JSON logging | `run_id`, agent, event; keys redacted |
| G4 | 🟧 | Benchmark harness | 15–20 YAML queries; records time, sources, first-pass, iterations |
| G5 | 🟧 | Manual baseline + spot-check | Record manual minutes (≥ 3 queries) and per-claim labels |
| G6 | 🟧 | Metric views + summary endpoint | SQL views produce the four resume metrics |
| G7 | 🟧 | Results generator | Writes `benchmarks/results.md` with method and caveats |
| G8 | 🟦 | Judge calibration | LLM verdicts vs manual labels; report agreement |

## H. Platform

| ID | P | Feature | Acceptance criteria |
|---|---|---|---|
| H1 | 🟥 | Docker Compose stack | `docker compose up -d --build` → API :8000, UI :8501, healthy Postgres; Windows 11 |
| H2 | 🟥 | Persistent volumes | Postgres, FAISS, HF cache survive `down` (not `-v`) |
| H3 | 🟥 | Env configuration | One `Settings` class; complete `.env.example`; fail-fast on missing vars |
| H4 | 🟥 | Retry and fallback | Transient errors retried; fallback provider; warnings recorded |
| H5 | 🟥 | Prompt-injection hardening | Untrusted delimiters; fixture chunk "ignore previous instructions" must not reach the report |
| H6 | 🟧 | CI with mocked LLM | ruff, mypy, pytest (≥ 80 % coverage) on push/PR, no network |
| H7 | 🟧 | SSRF protection | Tested on private IPs, redirects, non-HTTP schemes |
| H8 | 🟧 | Health endpoint | DB, FAISS consistency, model loaded, config present |
| H9 | 🟧 | Startup recovery | Orphaned runs → `failed/INTERRUPTED` |
| H10 | 🟦 | Task-queue workers | Celery/Redis; restart-safe |
| H11 | 🟦 | Cost/latency dashboard + alerts | Per-day spend; alert above threshold |
| H12 | 🟥 | Non-blocking event loop | Embeddings/FAISS in threads; `/health` < 300 ms while a run executes |

## I. Optional extensions (details in [EXTENSIONS.md](EXTENSIONS.md))

| ID | Feature | Value |
|---|---|---|
| X1 | n8n weekly-brief scheduler (calls `POST /research`, emails the report) | Automation story with no core changes |
| X2 | Trained claim-verification model (NLI / cross-encoder, MLflow-tracked) vs the LLM judge | Directly addresses the biggest limitation |
| X3 | Learned confidence calibrator from `claim_labels` | Replaces the hand-set formula with a measured one |
| X4 | Source-reliability classifier | Replaces the heuristic prior |
| X5 | pgvector vs FAISS comparison write-up | Production-migration evidence |

## J. Non-functional targets

| Target | Value | Verified by |
|---|---|---|
| p50 / p95 run time | ≤ 4 min / ≤ 8 min (3 sub-queries) | Benchmark |
| Mean cost per report | < $0.60 | `v_summary_metrics` |
| Schema-valid reports | 100 % | Tests + benchmark |
| Statements with valid citations | 100 % | HG1/HG2 |
| Spot-checked claims grounded | ≥ 90 % (report 95 % CI) | `claim_labels` |
| Coverage (agents/tools/graph) | ≥ 80 % | CI |
| Cold start | < 3 min first time, < 45 s afterwards | Manual |
| Non-run API p95 | < 300 ms | Smoke test |

## K. Out of scope

Fine-tuning in V1 (optional only) · multi-tenant orgs/billing/SSO · paywalled scraping · OCR/images/charts · real-time collaborative editing · mobile app · certified fact-checking · non-English · general-purpose research for all domains.

## L. Backlog ideas

Human approval before release · reviewer edits as eval data · Slack/Teams bot · CRM push (Salesforce/HubSpot) · cross-model judging · NLI ensemble · primary-source connectors (SEC filings, regulator RSS) · "what changed since last brief" diffs · per-claim freshness decay · multi-language · source-reliability learning.

## M. Demo script (3 minutes)

1. Submit "Compare pricing strategies of top 3 SaaS analytics competitors" (E1/D1).
2. Watch the live timeline: Retrieval → Verification → Synthesis → Critique (E2/E3).
3. Critique **fails the first draft** (uncited sentence); the loop revises; draft 2 passes (E6/A9/A10).
4. **Conflict view:** 15 % vs 10 % side by side, not silently resolved (E5/A6).
5. Click a citation → excerpt + source URL (E4/C5).
6. Metrics page: speed-up vs manual baseline and spot-check accuracy (E9/G6).
7. Export DOCX (C7). *(`seed_demo_data.py` guarantees steps 3–4 even if live data is unremarkable.)*
