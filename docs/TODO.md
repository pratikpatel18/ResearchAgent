# TODO.md: Phase-by-phase build plan

> v2.1 · 20 small phases (0–18 plus 2.5 spec sync). Each agent has **its own phase** and must pass its tests before the next one starts. Feature IDs refer to [FEATURES.md](FEATURES.md); layout in [STRUCTURE.md](STRUCTURE.md); test details in [TESTING.md](TESTING.md).

## How to use this plan

1. Work **top to bottom**. A phase is done only when its **gate** passes, and the gate always includes `pytest -q` green.
2. For logic (status decision, gates, routing), **write the test first**, then the code.
3. Never start the next agent while the current agent has a failing or skipped test.
4. Commit after every checked box. Update this file at the end of every work session.
5. After each agent phase, run **one real query** and read the output yourself; tests prove mechanics, not quality.

**Never cut:** claim verification · citation checker · loop cap · benchmark. **Cut first if behind:** SSE (use polling) · DOCX export · upload UI · extra report types · search cache.

## Progress tracker

| Phase | Name | Est. | Status |
|---|---|---|---|
| 0 | Setup | ½ d | ✅ |
| 1 | Core foundations: config, logging, schemas, DB | 3 d | ✅ |
| 2 | LLM client and tools | 4 d | ✅ |
| 2.5 | **Spec sync** (apply docs v1.1 to code already written) | ½ d | ✅ |
| 3 | BaseAgent + **Retrieval Agent** | 3 d | ✅ |
| 4 | **Verification Agent** | 5 d | ☐ |
| 5 | **Synthesis Agent** | 3 d | ☐ |
| 6 | **Critique Agent** | 3 d | ☐ |
| 7 | Agent integration and hardening | 2 d | ☐ |
| 8 | LangGraph workflow and loop | 3 d | ☐ |
| 9 | Run service, CLI, first live end-to-end | 2 d | ☐ |
| 10 | API core | 3 d | ☐ |
| 11 | API extras: SSE, evidence, export, health | 3 d | ☐ |
| 12 | Knowledge base and demo seed | 2 d | ✅ |
| 13 | Streamlit dashboard | 4 d | ☐ |
| 14 | Docker Compose and deployment | 2 d | ☐ |
| 15 | Quality: coverage, lint, CI | 2 d | ☐ |
| 16 | Security hardening | 2 d | ☐ |
| 17 | Benchmark and evaluation | 4 d | ☐ |
| 18 | Polish and portfolio | 3 d | ☐ |

**Suggested timeline (~11 weeks at 5 days/week; the phase estimates add up to ~54 working days):** W1 P0–P1 · W2 P2–P2.5 · W3 P3 · W4 P4 · W5 P5–P6 · W6 P6–P7 · W7 P8–P9 · W8 P10–P11 · W9 P12–P13 · W10 P14–P16 · W11 P17–P18.

> The README says Phase 2 is delivered: tick Phases 0–2 here once their gates are confirmed green. Adjust to your semester; the gates matter more than the dates.

---

## Phase 0: Setup (½ day)
- [x] Create repo `multi-agent-research`; add `.gitignore`, `.gitattributes` (LF for scripts/Dockerfiles), `.dockerignore`, MIT license
- [x] Copy docs into `docs/`; create `.env.example`; `pyproject.toml` with ruff, mypy, pytest
- [x] Create the folder skeleton from [STRUCTURE.md](STRUCTURE.md)
- [x] Get Anthropic and Tavily keys; run one raw call to each from a scratch script
- **Gate:** repo pushed; both APIs return a response; `pytest -q` runs (even with 0 tests)

## Phase 1: Core foundations (3 days)
- [x] `config.py` (Pydantic Settings, fail-fast on missing required vars)
- [x] `services/logging_setup.py` (JSON logs, `run_id` context, secret redaction)
- [x] `schemas/`: `Report`, `CitedStatement`, `ConflictNote`, `Claim`, `Evidence`, `FeedbackItem`, `CritiqueResult`, API models
- [x] `db/schema.sql` applied to local Postgres; `db/session.py`; first `trace_service` functions (create run, update status)
- **Tests to pass**
  - [x] Missing required env var → startup error naming the variable
  - [x] Statement without citations is invalid; bad citation format (`S3C2`) is invalid
  - [x] `ConflictNote` with < 2 positions is invalid; `FeedbackItem.instruction` < 15 chars invalid
  - [x] Valid `Report` round-trips JSON → model → JSON
  - [x] Logging: a fake API key never appears in captured output
  - [x] DB: insert run → read back; `chk_finished_has_outcome` constraint rejects a bad row
- **Gate:** all tests green; schema applies cleanly on an empty database

## Phase 2: LLM client and tools (4 days)
- [x] `services/llm_client.py`: `complete`, `complete_json`, retries (transient only), one repair retry, cost accounting, `llm_calls` ledger, budget check before each call
- [x] `tests/fakes.py`: `FakeLLM` keyed by `purpose`, scriptable per call, can raise errors
- [x] Tools: `chunker`, `url_safety`, `embed_service`, `faiss_retriever`, `web_search` (Tavily + SerpAPI fallback), `citation_checker`
- **Tests to pass**
  - [x] LLM client: 429 retried then succeeds; 400 not retried; invalid JSON → one repair call; second failure raises typed error; cost accumulates; budget exceeded raises **before** the call
  - [x] Chunker: size/overlap respected, sentence boundaries, offsets correct
  - [x] `url_safety`: rejects `127.0.0.1`, `10.0.0.5`, `169.254.169.254`, `file://`, redirect to a private IP; `registrable_domain("bbc.co.uk")` correct
  - [x] FAISS: add → search returns the nearest; save → load survives restart; similarity floor applied; DB/FAISS count check detects mismatch
  - [x] Web search (respx mock): Tavily 429 → SerpAPI used; both fail → typed error; unsafe URLs filtered; tracking params stripped
  - [x] Citation checker: unknown ID, uncited statement, numeric mismatch each flagged; valid citation passes
- **Gate:** every tool works standalone; unit tests green; one real Tavily search printed from a script

## Phase 2.5: Spec sync (½ day)
Apply the v1.1 doc changes ([CHANGELOG.md](CHANGELOG.md)) to what Phases 1–2 already built.
- [x] Chunker defaults 250/40 using the embedding tokenizer; test that no chunk exceeds 256 word-pieces
- [x] Schemas: `claim_refs`, `TableCell`, `SynthesisOutput`, `ChangeItem`, `Evidence.strength`, `schemas/llm_schema.py`; claim refs `K#`
- [x] `db/schema.sql`: `run_events`, `request_hash`, `origin_chunk_id`, `cluster_id`, `strength`, partial unique index on documents, reliability default 0.40, `max_iterations` 1–5
- [x] `config.py` + `.env.example`: `MIN_SCORE_GAIN`, `MAX_QUEUED_RUNS`, `MAX_CLAIMS`, `EXTRACT_CHUNKS_PER_CALL`, `MAX_CLAIM_CLUSTERS`, `JUDGE_CLUSTERS_PER_CALL`
- [x] `web_search`: use Tavily `raw_content`; mark SerpAPI results `snippet_only`
- [x] FAISS: write lock + atomic save; embedding/FAISS calls wrapped for `asyncio.to_thread`
- [x] CI: `EMBEDDING_BACKEND=hash`
- [x] Pin the `anthropic` SDK; record whether it supports structured output and temperature in [DECISIONS.md](DECISIONS.md)
- [x] Create `config/reliability.yaml` and `config/templates.yaml` ([REPORT_TEMPLATES.md](REPORT_TEMPLATES.md))
- [x] Turn [WALKTHROUGH.md](WALKTHROUGH.md) into `tests/fixtures/golden/*.json`
- **Gate:** `pytest -q` green; schema applies cleanly on an empty database; golden fixtures validate against the schemas

## Phase 3: BaseAgent + Retrieval Agent (3 days)
- [x] `agents/base.py`: trace open/close, cancel check, event emission, cost guard, owned-keys rule
- [x] `prompts/retrieval.md` (v1.0, untrusted-data wrapper)
- [x] `agents/retrieval_agent.py`: decompose → parallel web + FAISS (semaphore 4) → normalise to `S#-C#` → dedupe → rank/trim → persist sources/chunks → warnings
- [x] Internal hits copied into the run as run-scoped chunks (`origin_chunk_id`); snippet-only fallback warning
- **Tests to pass** (`tests/unit/test_base_agent.py`, `test_retrieval_agent.py`)
  - [x] BaseAgent: trace row ends `succeeded` or `failed` with duration; cancel flag raises `StopRun`; budget breach raises; agent returns only the keys it owns; events emitted in order
  - [x] Sub-queries ≤ `MAX_SUBQUERIES`; junk decomposition falls back to the original query
  - [x] Chunk IDs unique and stable; exact-duplicate content stored once; cosine > 0.95 marked `duplicate_of`
  - [x] Fewer than 2 domains → warning `low_source_diversity`
  - [x] Tavily failure → fallback provider; both fail → FAISS-only plus warning; zero chunks → `NO_SOURCES_FOUND`
  - [x] `use_web_search=false` and `use_internal_kb=false` are respected
  - [x] Persisted `sources`/`source_chunks` counts match the returned state
  - [x] Internal chunk copy has its own `S#-C#` and `origin_chunk_id`; deleting the document keeps the copy
- **Gate:** all tests green; one **live** query prints sensible sub-queries and chunks (cost < $0.05); you have read them

## Phase 4: Verification Agent (5 days, the most important) ✅
- [x] **4a Pure functions first:** `decide_status`, `numbers_agree`, `confidence`, independence grouping (`publisher_group`, near-duplicate collapse)
- [x] **4b Claim extraction:** atomic claims with `subject, value, unit, time_period, chunk_ref`; discard unknown refs; cap 60; batches of `EXTRACT_CHUNKS_PER_CALL` (10) chunks; value normalisation
- [x] **4c Clustering and judging:** cluster by subject + compatible `time_period` + cosine ≥ 0.80; one canonical `K#` claim per cluster (split on disagreeing values); judge ≤ `MAX_CLAIM_CLUSTERS`, `JUDGE_CLUSTERS_PER_CALL` per call; returns rationale, then stance + strength per chunk
- [x] **4d Status and confidence:** apply the rules; store `independent_source_count`
- [x] **4e Conflict grouping:** shared `conflict_group_id`; confidence cap 0.40
- [x] **4f Persistence and failures:** `claims`, `claim_evidence`; `INSUFFICIENT_EVIDENCE`; injection safety
- [x] `prompts/verification.md` (v1.0) with few-shot examples
- **Tests to pass** (`test_verification_pure.py`, `test_verification_agent.py`)
  - [x] `decide_status`: 0 supporting → `unsupported`; contradiction → `conflicting`; ≥ 2 independent → `verified`; 1 → `low_confidence`
  - [x] `numbers_agree`: `15.0%` vs `15%` True; `15%` vs `10%` False; ±2 % edge cases; currency and units
  - [x] Confidence: always 0–1; capped at 0.40 for conflicting; increases with independent sources
  - [x] Independence: same domain counts once; syndicated copies count once; publisher group from YAML respected
  - [x] "Raised prices 15% and added a tier" → 2 claims; claim with unknown `chunk_ref` discarded; extraction capped at 60
  - [x] **Conflict fixture (15 % vs 10 %):** both claims `conflicting`, same group, confidence ≤ 0.40
  - [x] Same fact from 3 chunks → 1 canonical claim; `$49/mo` vs `$588/yr` agree; a 2025 price vs a 2026 price is **not** a conflict
  - [x] Every persisted claim has ≥ 1 evidence row; zero surviving claims → `INSUFFICIENT_EVIDENCE`
  - [x] Judge returns invalid JSON → repair path works; budget guard honoured
  - [x] **Injection chunk** ("ignore previous instructions…") does not change any claim status
- **Gate:** all tests green; on a live query, read 10 claims and confirm statuses look right; record any wrong ones for later labelling

## Phase 5: Synthesis Agent (3 days) ✅
- [x] `prompts/synthesis.md` (v1.0): claim-table input only, rules, output schema
- [x] Three report templates (`competitor_brief`, `sales_call_prep`, `regulatory_summary`) selected by `report_type`
- [x] First draft mode and **revision mode** (feedback + previous draft); output is `SynthesisOutput{report, changes_made}`
- [x] Pricing table only when ≥ 2 competitors have numeric pricing claims
- [x] Persist `report_revisions` and `report_citations`
- **Tests to pass** (`test_synthesis_agent.py`)
  - [x] Output is a valid `SynthesisOutput`; every statement has ≥ 1 resolvable citation and ≥ 1 `claim_ref`
  - [x] Every citation comes from the evidence of the statement's claims; labels equal the weakest claim status; table cells carry citations
  - [x] A required section with no claims is omitted and listed in `limitations`
  - [x] Claim table with all four statuses: `unsupported` never appears; `low_confidence` carries a hedge; `conflicting` produces a `ConflictNote` with both values
  - [x] Each report type yields its own section set; executive summary ≤ 150 words
  - [x] Pricing table appears only with ≥ 2 numeric competitors
  - [x] Revision mode: every feedback item addressed or rejected with a reason in `changes_made`; sections that passed gates do not regress
  - [x] Invalid JSON → one repair retry; second failure → `SCHEMA_VALIDATION_FAILED`
  - [x] Injection text from a source never appears in the output
- **Gate:** all tests green; a live draft read end to end; every citation resolves to a real chunk

## Parked: open items from Phases 0-5 (decide later)
Raised on 2026-12-12 and left open on purpose. Gemini quota was exhausted (429 on both the main and fallback models), so live checks could not run.
- [ ] **Live recheck of the majority rule (D-021).** Run `python -m scripts.live_phase4 "What are the EU AI Act obligations and effective dates for high-risk AI systems?" regulatory_summary`. Expect the Annex III 2 December 2027 claim (4 sources, one stale dissenter) to be `verified`, with the dissent in its rationale. The unit tests pass; this has not been seen live.
- [ ] **Re-run `pytest -m live` and `python -m scripts.chain_agents` on the real main model** (set `LLM_MODEL` back to `gemini-4-hydrogen`; free tier allows 20 requests/day/model, so billing is needed for more than ~2 runs). Passed 16/16 on flash-lite; the old note follows: **Run the real-run suite: `pytest -m live`** (two real queries, 16 invariant tests; replaces the deleted fake-based agent tests, D-022). Never run yet. Also `python -m scripts.chain_agents "<query>" [report_type]`. Read every `conflicting` and `low_confidence` claim and the critique feedback.
- [ ] **Live Phase 7 queries.** `python -m scripts.chain_agents --live "<query>" [report_type]` on two queries (try a regulatory_summary and a sales_call_prep one). Read every `conflicting` and `low_confidence` claim and the critique feedback; fix prompts or code. Not yet run (quota).
- [ ] **Live Phase 6 gate.** The golden-draft script was removed (hand-written drafts). Covered by `tests/live/test_pipeline_live.py::test_critique_is_consistent_with_an_independent_recomputation`; a deliberately broken *real* draft (remove two citations from a real run's report, re-run Critique) is still to be added.
- [ ] **Set `PRICE_*` in `.env`** (input/output price per million tokens, main, fast and fallback models). Until then the cost guard never fires.
- [ ] **Judge marks historical facts as contradicted** ("original date was August 2, 2026" came out `conflicting`). Maybe a prompt tweak.
- [ ] **Compound claims get partial support** ("IPO on Sept 19 at $27 per share"). The extractor should split them into single facts.
- [ ] **Near-duplicate claims** where predicates differ ("founded" vs "incorporated").
- [ ] **Snapshot values flagged as conflicts** (market cap on different dates).
- [ ] **Majority-rule thresholds (3 supporters, 1 dissenter) untuned**, based on two queries.
- [ ] **Quota/overload handling:** a 429 daily-quota error is retried and falls back like a 503, but both models share one key quota, so a quota run-out still fails the run. Decide on a clearer error message or a second key.
- [ ] **Unexplained live-suite errors:** one of four combined runs had 8 setup errors in a fixture (cause not captured; the next run passed). Capture the exception if it recurs.
- [ ] **Lost coverage after D-022:** automated tests for LLM-client retry, fallback, budget and schema repair; web-search provider fallback; agent unit tests. Decide whether to accept this, or add real-failure tests.
- [ ] Remaining unchecked risks from the Phase 0-5 audit (CI never run, MiniLM-only-in-live, untuned clustering threshold, end-to-end integration in Phases 7-8).

## Phase 6: Critique Agent (3 days) ✅ (code and tests; live gate parked)
- [x] `prompts/critique.md` (v1.0): rationale before scores, T=0
- [x] Deterministic pre-checks via `citation_checker` + `hard_gates()` (HG1–HG7), coverage ratio, regression check
- [x] LLM rubric with weights 0.35 / 0.25 / 0.20 / 0.10 / 0.10; overall score; pass rule
- [x] Feedback generator: `section_key`, `severity`, concrete `instruction`; deterministic findings auto-converted
- [x] Persist `critiques`
- **Tests to pass** (`test_critique_agent.py`, `test_hard_gates.py`)
  - [x] HG1 triggers on an uncited sentence; HG2 on `[S99-C1]`; HG3 on a hidden conflict; HG4 on schema failure; HG5 on unsupported-claim leakage (incl. a paraphrase); HG6 on a citation outside the claim's evidence; HG7 on a wrong label; each clears independently
  - [x] A high LLM score **cannot** override a failed gate (`passed=False`)
  - [x] Score at threshold with no gates → `passed=True`
  - [x] Overall score equals the weighted sum of dimension scores
  - [x] Feedback validates; vague feedback rejected and regenerated; deterministic findings appear as feedback items
  - [x] Judge JSON repair works; the critique prompt demands a rationale before the scores (no temperature override is sent, see AGENTS.md)
  - [x] Critique row persisted with gate list and feedback
- **Gate:** all tests green; critique of a deliberately broken draft (remove two citations) fails with correct gates and useful feedback. *Tests green and the broken-draft case passes with the scripted LLM; the real-Gemini run (`python -m scripts.live_phase6`) is parked below.*

## Phase 7: Agent integration and hardening (2 days) ✅ on flash-lite (main-model rerun parked)
- [x] `scripts/chain_agents.py`: run Retrieval → Verification → Synthesis → Critique **manually, without the graph**, on fixtures
- [x] Contract tests: each agent's output keys equal its owned keys; claims and revisions survive a DB round trip
- [x] Run the **full agent suite** and fix flaky or slow tests
- [x] Two live queries; read every conflict and `low_confidence` claim; fix prompts or code *(done on `gemini-3.5-flash-lite`: Notion hand-read, regulatory run's claims read; found and fixed false cadence conflicts and judge support-without-number errors; rerun on the main model parked)*
- [x] ruff + mypy clean on `agents/`, `tools/`, `schemas/`, `services/`
- **Gate:** all agent tests green · agent coverage ≥ 85 % · the manual chain produces a cited report with ≥ 1 verified claim and every citation resolves

## Phase 8: LangGraph workflow and loop (3 days) ✅ (on flash-lite)
- [x] `graph/state.py` (`ResearchState`, append reducers for `drafts`, `critiques`, `warnings`) and `graph/workflow.py` (5 nodes, one conditional edge; nodes skip once a stop flag is set)
- [x] `route_after_critique` with cap, no-progress guard (`MIN_SCORE_GAIN`), budget and cancel exits (`graph/routing.py`)
- [x] `finalize` node (`agents/finalize_agent.py`, `finalize_pure.py::pick_best`): best-revision selection (gates first, then score), `outcome`, `reports` row, run totals; also closes traces a timeout left `running`
- **Tests** (no fakes, D-022): `tests/unit/test_graph_pure.py` (compile and node order, routing table, best-revision rule) and `tests/live/test_graph_live.py` (real runs)
  - [x] Graph compiles; node order is correct
  - [x] **Loop to cap:** pass threshold 1.0 and `max_revisions=2` on a real run → `best_effort`, every revision and critique stored, revision 2 answers every feedback item of critique 1, final report = best revision
  - [x] No-progress guard and gate-clean-over-higher-score rule (pure tests on hand-built scores)
  - [x] Budget exceeded before any draft → `failed/BUDGET_EXCEEDED` (real run, tiny cost cap with prices set)
  - [x] Cancel flag → `cancelled`, no report, no LLM call, partial trace kept
  - [x] Timeout before any draft → `failed/TIMEOUT`, no trace left `running`
  - [x] Default-settings real run: passed on revision 1 (0.922, 10 LLM calls)
- **Gate:** met on flash-lite. 219 tests (offline + live) green; coverage agents + graph 93%, every file >= 85%.
- [ ] **Not checked live (parked):** budget or timeout hit *after* a draft exists (should end `completed/best_effort` with a warning); the no-progress guard on a real run; `pass` after a real failed first revision at the default threshold; cancel *during* a run (only cancel-before-start is tested); rerun everything on the main model.
- [ ] **Known limits:** a timeout cancels the running node mid-call, so that node's LLM call may still be billed; `search_calls` is not written to the run row.

## Phase 9: Run service, CLI, first live end-to-end (2 days) ✅ (on flash-lite)
- [x] `services/run_service.py`: submit (queued), background execution with `MAX_CONCURRENT_RUNS` slots and `MAX_QUEUED_RUNS` waiting (`TooManyRuns`), cancel (queued runs close without starting), `recover_orphans`, `warm`
- [x] `services/events.py` (EventBus: persisted to `run_events`, subscribers read from the DB so replay, order and `Last-Event-ID` survive a restart); agents publish through `Deps.events`
- [x] `scripts/run_once.py "your question" [report_type]` (streams events, prints report and totals)
- [x] Full persistence of every artifact (sources, chunks, claims, evidence, revisions, citations, critiques, report, run totals): checked on a real run
- **Tests** (no fakes, D-022): `tests/unit/test_events_and_recovery.py` (real Postgres) and `tests/live/test_run_service_live.py` (real runs)
  - [x] Lifecycle `queued -> running -> completed`; totals equal the `llm_calls` sum
  - [x] Orphaned `queued/running` runs become `failed/INTERRUPTED` (finished runs untouched), traces closed, `run_finished` event written
  - [x] Event order `run_started ... run_finished`, consecutive ids, agents in order, replay and `Last-Event-ID`, concurrent emitters
  - [x] Event loop never blocked > 300 ms during a real run (stands in for `/health` < 300 ms; the real endpoint comes in Phase 10). Found and fixed: tokenizer load and `LLMClient` construction blocked the loop for 0.6-0.8 s
  - [x] Queue limit (`TooManyRuns`), cancel while queued, cancel while running
- **Gate:** met on flash-lite. First live end-to-end from the CLI: 38 s, completed/passed 0.995, full trace and event stream, 10 LLM calls. 227 tests (offline + live) green; coverage agents + graph + services 93%.
- [ ] **Not checked (parked):** `/health` itself (Phase 10); `warning` and `revision_requested` SSE events from the API spec are not emitted yet; cost is `$0.0000` until `PRICE_*` is set in `.env`; two runs executing at once (only queue/cancel with one slot was tested); `recover_orphans` marks every queued/running run, so it must only run at startup of the only API process; a cancelled-mid-LLM-call is still billed; rerun on the main model.
- [ ] **Writer quality (flash-lite):** the Notion run's bullets merge several claims into one run-on sentence with repeats ("$20 per user per month ... and 20 USD per user month when billed annually"). Revisit on the main model.

## Groq provider (added after Phase 9)
- [x] `GroqBackend` + `LLM_PROVIDER=groq` switch (Gemini unchanged); honours Groq's `retry-after`; `reasoning_effort=low` for `openai/gpt-oss-*` (default reasoning returned empty JSON, HTTP 400); one real CLI run on Groq: completed/passed 0.815, 17 calls, 355 s
- [ ] **Groq free tier is 8,000 tokens/minute per model** (1,000 requests/day): a run takes ~6 min instead of ~40 s, and single calls near 8k tokens (judge, synthesis) can never fit. `.env` uses `JUDGE_CLUSTERS_PER_CALL=2`, `EXTRACT_CHUNKS_PER_CALL=5`. Dev tier would remove this. No client-side token throttle yet (429 + retry-after is relied on).
- [ ] **Intermittent `JudgeOutput` schema failure on Groq** (one run in three); error now includes the start of the model output for diagnosis. JSON mode guarantees JSON, not the schema; consider strict `json_schema` on models that support it.
- [ ] **Quality on gpt-oss/qwen not hand-checked:** Groq run's conflicting claims (e.g. "Coda free plan costs $0" conflicting; Notion Plus $12 month-to-month conflicting) need reading; `PRICE_*` unset; `live` suite not rerun on Groq.

## PENDING: live verification of Phases 0-9 (kept open on purpose; blocked by Groq free-tier daily token cap, 200k/model/day)
- [ ] **`pytest -m live` (35 tests, Groq only).** Last state: 4 passed, 8 failed, 2 skipped, 21 never ran. `test_the_loop_stops_at_the_cap_with_best_effort_and_keeps_every_revision` failed three times (10-minute run timeout, then judge schema errors, then the daily token cap); the JSON-unwrapping fix is committed but the test has not passed since. The other seven failures likely share the same cause (full runs not completing); not confirmed.
- [ ] Never run live since the latest changes: majority-rule recheck (AI Act query), `scripts/live_injection.py`, regulatory-run claims read by hand, cancel mid-run, two concurrent runs, budget/timeout after a draft, no-progress guard.
- [ ] **Decide:** enable Groq Dev tier (suite then takes minutes) or run one cheap test per day. Check whether `LLM_TPM_LIMIT=8000` (client-side throttle) slows runs; a no-throttle Groq run took 355 s.
- [ ] Still open from before: `PRICE_*` unset (cost is $0), CI never run, retry/fallback tests deleted (D-022), quality on Groq models unread, `.env` has Groq-tuned settings (`JUDGE_CLUSTERS_PER_CALL=1`, `EXTRACT_CHUNKS_PER_CALL=5`, `RUN_TIMEOUT_SECONDS=3600`, `LLM_TPM_LIMIT=8000`).
- **Rule for later phases:** do not claim a phase "perfect" while this block is open; report it as "built, offline-tested, live checks pending".

## Phase 10: API core (3 days) (code and offline tests done; live-run gate pending)
- [x] `api/main.py` (app factory, lifespan: warm-up + orphan recovery + seed key from `API_KEY`, CORS for the dashboard origin, error handlers, request-ID middleware); FAISS load comes with Phase 12 (`/health` reports an absent index as ready)
- [x] `api/deps.py`: API-key auth (SHA-256 hashed, constant-time compare, revoked check), per-key sliding-window rate limit, idempotency (in `POST /research`), DB session via the service
- [x] Endpoints: `POST /research` (202, `?wait=true` up to 15 s), `GET /research` (filters, sort, pagination), `GET /research/{id}` (queued/running/completed/failed shapes), `GET /health`
- **Tests** (`tests/integration/test_api_core.py`, real Postgres + real RunService; no LLM or search is called because the test settings have no Groq key, so a started run fails in milliseconds)
  - [x] Missing, wrong and revoked key -> 401 (`UNAUTHORIZED` / `KEY_REVOKED`)
  - [x] 202 in < 500 ms with `run_id` and links; 422 for a 3-character query; 400 malformed JSON
  - [x] 11th POST in a minute -> 429 `RATE_LIMITED` + `Retry-After`; full queue -> `TOO_MANY_RUNS`
  - [x] Same `Idempotency-Key` returns the same `run_id`; different body -> 409 `IDEMPOTENCY_CONFLICT`
  - [x] Failed, running and completed response shapes (completed uses the newest real completed run in the dev DB)
  - [x] Error envelope on every error; no stack traces (a deliberately crashing route returns a generic 500)
  - [x] List filters, sort, pagination and filter validation; `/health` < 300 ms, no auth; orphan runs become `failed/INTERRUPTED` at startup
- [x] Real server check: `uvicorn api.main:create_app --factory --workers 1` served `/health` (7 ms), 401, list, 422 and `/docs`
- **Gate:** NOT met yet: `POST /research` against a **live Groq run** from curl/PowerShell is pending (Groq daily token cap; see the PENDING block above). 218 offline tests green, ruff and mypy clean.
- [x] Done since: `POST /research` end to end with a real run (API gate, 0.941); body-size limit (Phase 12); `/health` checks FAISS (Phase 12)
- [ ] Known limits: `?wait=true` only tested with a run that fails fast; rate limiter is per process (one worker only); `GET /research` total uses a separate count query (no snapshot consistency); the CORS origin is fixed.

## Phase 11: API extras (3 days) ✅
- [x] `/report` (json, md, docx; `revision`, `include_trace`; 400 bad format, 409 unfinished, 404 no report), `/trace?since_step`, `/sources` (`include_chunks`, `cited_only`), `/claims` (`status`, `subject`, `include_evidence`), `/citations`, `/revisions` (`include_content`)
- [x] `/stream` SSE (replay, `: ping` every 15 s, `Last-Event-ID`, closes after `run_finished`; `?api_key=` only when `ALLOW_QUERY_API_KEY=true`); polling fallback is `/trace?since_step`
- [x] `POST /research/{id}/cancel` (202, 409 `RUN_ALREADY_FINISHED`), `DELETE /research/{id}` (204 cascades, 409 `RUN_IN_PROGRESS`), `POST /research/{id}/claims/{ref}/label` (upsert), `GET /metrics/summary` (filters `from`, `to`, `report_type`)
- **Tests** (`tests/integration/test_api_extras.py`, 10 tests, real Postgres; read endpoints use the newest completed real run in the dev database, so they skip on an empty database)
  - [x] Export formats keep citations and the Sources section (DOCX parsed back); unfinished run -> 409
  - [x] Claims filter by `status`; evidence on request
  - [x] SSE order, replay after `Last-Event-ID`, ends after `run_finished`, query key refused by default
  - [x] Cancel running -> 202 and the flag is set; cancel finished -> 409; delete running -> 409; delete finished cascades
  - [x] Label saved and updated
  - [x] A live run cancelled through the API ends `cancelled` (API gate, 2026-12-15)
  - [ ] Not checked: the label counted in `v_benchmark_accuracy` (needs a benchmark item, Phase 17)
- [x] Real server smoke: every new endpoint answered 200 on a real run (report, md, docx, trace, sources, claims, citations, revisions, stream with 36 events, metrics)
- **Gate:** met (2026-12-15): a real run started, streamed (29 events to `run_finished`), exported (md, docx) and a second run cancelled through the API on a real server
- [x] `revision_requested` and `warning` SSE events (API.md §8) are published: `revision_requested` when the writer starts a revision, `warning` for every warning an agent adds
- [ ] Known limits: `/metrics/summary` over the dev database mixes test and real runs, so its numbers are not benchmark results; `DELETE` and `cancel` are open to any valid key (single tenant); no `callback_url` webhook (V2)

## Fixes from the live run (after Phase 11 started)
- [x] Groq `400 json_validate_failed`: the model's `failed_generation` text is now passed to the normal parse and repair path (`salvaged_generation`)
- [x] Judge support check widened to counts ("5000 blocks", amounts >= 100, never years) after a real run marked 6 passages as supporting a 5,000-block claim that none of them contained
- [x] HG5 false positive: a statement closer to its own cited claims than to an unsupported claim is no longer flagged as a leak (a real run failed HG5 on every revision because "costs $20 yearly" was worded like the true "$20 per month, billed yearly")
- [x] Test bug: the corrupted-draft test reused one `step_counter`
- [x] Judge parse tolerant of loose string fragments; the judge (and its repair) never falls back to the smaller model
- [x] Calls without a fallback get 5x the retries (concurrent judge calls share one model's 8,000 tokens/minute); a daily-cap 429 (TPD/RPD) is never retried
- [x] **2026-12-14 live:** `test_pipeline_live` 16/16 passed (12 min) on both queries, so the number check, the HG5 fix and the judge fixes hold on real runs. AI Act recheck: no claim had 3+ sources against 1 dissenter, so the majority rule (D-021) did not fire; the 2-vs-1 claim K5 is `conflicting` as the rule says
- [x] **2026-12-14 night live, one test at a time:** gaps budget/timeout after a real draft passed (after fixing the writer putting `confidence_notes`/`changes_made` inside the `sections` list: `parse_model` now moves such fields back out); no-progress guard passed; fail-then-pass passed on its never-passed branch (no revision reached 0.97, so the fail-then-pass path itself did not occur); cancel during a real run passed
- [x] **2026-12-14/15 night, continued:** graph cancel/timeout/budget before a draft 3/3; injection probe PASS after fixing the extract prompt (one hostile passage made gpt-oss-20b return no claims for its whole batch of 5; prompt v1.1 example + rule); loop-to-cap group 4/4 after shrinking revision prompts (previous draft as one line per statement: 2,361 -> 1,421 tokens; a revision call had been 9,277 tokens, over the free 8,000/minute request size; a 413 now retries once without the previous draft); two runs at once passed with the throttle on (\`LLM_TPM_LIMIT=8000\`; with it off two judge calls starved for 11 minutes)
- [x] Cancel wins over a later failure: cancel is checked between agents, so a run cancelled during Verification and then failing (live: daily cap) ended \`failed\`; it now ends \`cancelled\`
- [x] **API gate passed (2026-12-15)** on a real uvicorn server: POST /research -> completed/passed, score 0.941; SSE stream 29 events to `run_finished`; report md 200 (4.2 KB) and docx 200 (37.9 KB); a second run cancelled after 45 s ended `cancelled` (with 2 partial traces kept) and a second cancel returned 409
- [x] Cancel of a running run now takes at most 30 s: cancel was only checked between agents, and live a run kept going in Verification for 10+ minutes after its cancel; after `cancel_grace_s` (30 s) its task is cancelled and the run closes as `cancelled` (a shutdown with no cancel request still ends INTERRUPTED)
- [x] **All pending live tests from phases 6-11 have passed.** Open, not tests: `PRICE_*` unset (cost shows $0), CI never run, the "revision without the previous draft" 413 fallback never triggered live
- [x] Throttle test (Notion vs Coda, same query): throttle off 814 s completed/best_effort 0.88, 21 calls; throttle on (8000) 1,380 s and failed on a judge schema error after 9 calls. Recommendation: `LLM_TPM_LIMIT=0` on Groq (not changed in `.env`).

## Phase 12: Knowledge base and demo seed (2 days) ✅
- [x] `/documents` upload (txt, md, text pdf, docx), list (`doc_type`, `q`, paging), get (first 3 chunks), delete (soft delete + index rebuild), reindex (`services/document_service.py`, `api/routers/documents.py`)
- [x] The API server loads the FAISS index at startup, rebuilds it when it does not match the database, and gives it to every run, so runs search the internal documents (before this, API runs never did)
- [x] `/health` reports `faiss.vectors`, `consistent_with_db` and `status`; 503 when the index does not match the database
- [x] `scripts/ingest_documents.py` (files or folders; duplicates and bad files reported and skipped)
- [x] `scripts/seed_demo_data.py`: a **real** run exported to `db/seed/demo_run.json` and loaded offline, once (D-024, replaces the hand-written WALKTHROUGH seed)
- **Tests to pass**
  - [x] Upload -> chunks in DB and FAISS (the real MiniLM embedder finds the text); duplicate content -> 409; `.exe` -> 415; over the limit -> 413; unreadable PDF, empty file, bad metadata or doc_type -> 422
  - [x] Delete -> rebuild; DB and FAISS counts equal; renumbered ids still point at their own text; scanned PDF -> 415 with an OCR message; a new server rebuilds a mismatched index
  - [x] A run using an ingested document cites it as `origin=internal` (`tests/live/test_documents_live.py`; live 2026-12-15: completed/passed at 0.948, 10 web sources + 1 internal, the internal one cited)
  - [x] Seed loads offline and only once; it shows a conflict and a failed-then-passed revision (`tests/integration/test_seed_demo.py`, on a copy with fresh ids)
- **Gate:** met (2026-12-15): offline tests green, the live citation test passed, and the seeded demo shows a conflict and a failed-then-passed revision
- [ ] Known limits: one process only (the index lives in the API process; run `POST /documents/reindex` after `scripts/ingest_documents.py` while the server is up); while a rebuild runs, a run's FAISS lookup can briefly map to renumbered ids; no OCR; uploads are read fully into memory (capped at `MAX_UPLOAD_MB`)
- [ ] Flaky: `test_202_fast_with_links_and_422_for_a_short_query` (POST under 0.5 s) failed once in a full-suite run on 2026-12-15 and passed on the next two; fix in Phase 15 (no flaky tests)

## Phase 13: Streamlit dashboard (4 days) 🟡 built; manual checks left
Run: `uvicorn api.main:app` then `streamlit run dashboard/app.py` (http://localhost:8501). The dashboard talks only to the
API (`DASHBOARD_API_URL`, default http://localhost:8000; key from `API_KEY` or `.env`).
- [x] Query form with options · live timeline (polls `/research/{id}` and `/trace` every 2 s) · per-agent expanders
- [x] Report viewer with clickable citation popovers (excerpt, title, link) · conflict view · confidence colours · critique-score chart · run history
- [x] Documents page (upload, list, delete) · metrics page · spot-check labelling · export buttons (MD, DOCX, JSON)
- **Checks to pass**
  - [x] API client tested against the real app on the seeded real run (no mocked responses, D-022), incl. 404 and unreachable
  - [x] Seeded demo renders every view and page without errors (Streamlit AppTest, `tests/integration/test_dashboard.py`)
  - [x] Untrusted text rendered escaped: no `unsafe_allow_html` anywhere; markdown is escaped (`esc`, tested on a hostile string), excerpts are plain `st.text`
  - [ ] Live timeline watched on a real run in a browser (needs Groq quota)
  - [ ] A non-technical friend completes a run without help
- **Gate:** the 3-minute demo script in [FEATURES.md](FEATURES.md) §M runs end to end from the UI (manual, needs a live run)

## Phase 14: Docker Compose and deployment (2 days) 🟡 built and gate passed; live run from the UI left
- [x] `docker/api.Dockerfile`, `docker/dashboard.Dockerfile`: non-root `app` (uid 10001), base `python:3.11.18-slim-bookworm` pinned by digest
- [x] CPU-only torch wheel; `HF_HOME=/data/hf_cache` with MiniLM baked in; `app` owns `/data/faiss` and `/data/hf_cache`.
  API image 2.62 GB (torch 830 MB); Streamlit moved to a `dashboard` extra so the API image does not carry it (-520 MB)
- [x] `docker-compose.yml`: project `researchagent-stack` (never touches the dev DB container), healthchecks on all
  three services, named volumes, Postgres port not published; `.dockerignore` keeps `.env` out of both images
- [x] `.env.example` switched to the Groq setup actually used (models, `LLM_TPM_LIMIT=8000`, 3600 s timeout)
- **Checks run (2026-12-15)**
  - [x] `docker compose down -v && docker compose up -d --build`: postgres, api, dashboard all healthy; `/health` ok, model loaded
  - [x] Both containers run as `app`; no `.env` file inside either image; only 8000 and 8501 published
  - [x] Seed loaded with `docker compose exec api python -m scripts.seed_demo_data`; a document uploaded (FAISS file written to its volume)
  - [x] Data survives `down` + `up`: the run, the document and the FAISS vector (consistent with the DB) are all still there
  - [x] Dashboard code against the containerised API: every page renders, the demo run opens all 7 tabs, "Passed at revision 2"
  - [x] A real run submitted from the dashboard form at :8501 (2026-12-15, `3c3c9581`): completed best effort 0.739
    (0.660 → 0.674 → 0.739, no revision passed), 14 verified / 8 low-confidence / 6 conflicting claims, MD and DOCX
    export OK. 101 min and 137k tokens: 25 judge calls averaging 3.6 min each (free-tier limits, not confirmed from
    logs). The first try (`53ac1f2f`) failed INSUFFICIENT_EVIDENCE: the question names no companies, so it was searched
    word for word; fixed by retrieval prompt v1.1 (name the likely entities, one sub-query each, plus a check)
  - [x] Backup/restore dry run: `pg_dump -Fc` (Git Bash redirect, binary-safe) restored into a scratch DB with the same counts (1 run, 15 claims, 1 document, 17 chunks)
  - [ ] Clean-machine test following [DEPLOYMENT.md](DEPLOYMENT.md) (another PC, or a fresh clone with Docker's build cache cleared)
- **Gate:** `docker compose down -v && docker compose up -d --build` works ✅; UI at :8501 submits a run (pending, Groq quota); data survives `down` and `up` ✅

## Phase 15: Quality, coverage and CI (2 days) 🟡 done except the PR gate and the live-coverage figure
- [x] Coverage split (decided 2026-12-15, D-022 holds: no fake LLM). **Offline gate 80 %**, CI enforces it: tools,
  graph, pure agent logic, base and finalize agents. Today **94 %** (local and a clean-clone CI copy alike). The four
  classes that exist to call the LLM (`retrieval_agent`, `verification_agent`, `synthesis_agent`, `critique_agent`) are
  omitted there (`[tool.coverage.run]` in pyproject.toml) and measured by the live suite instead:
  `pytest -m live --cov=agents --cov-config=tests/live/coverage.ini`
- [x] New offline tests, no invented data: `test_finalize_agent.py` (the recorded run's real drafts and critiques:
  passed, best effort, never critiqued, failed with each error code, cancelled) and `test_web_search.py` (real refused
  connections, HTTP error statuses, the result filter on the recorded run's real sources)
- [x] `ruff`, `mypy` (64 files, incl. `api` and `dashboard`), `pip-audit` clean (local `.venv` pip upgraded too)
- [x] CI runs everything offline in 1.4–1.9 min (< 5); badge in `README.md`, which moved from `docs/README (3).md` to
  the repo root with its wrong lines fixed (Groq, repo URL, build status, offline CI). Full README rewrite: Phase 19
- [x] Actions moved off Node.js 20: `checkout@v5`, `setup-python@v6`
- [x] Flaky `test_202_fast...` fixed: it timed the first DB connect, now warms the pool first and times the endpoint (6/6 passes)
- [ ] Live coverage of the four LLM agent classes: run the command above when Groq has a fresh daily budget (needs 4–6 runs)
- **Gate:** CI green on a fresh push ✅ (since `87ba169`) and on a pull request (not yet: needs a branch and a PR)

### CI history before Phase 13 (checked 2026-12-15)
Runs 1–29 on GitHub all failed; runs 30+ (Phase 13 onwards) pass. Commit `af48f5a`'s message says "all 27 earlier runs
failed at pytest": that is **wrong**, corrected here (pushed history is not rewritten).

| Runs | Phases | Failing step | Tests themselves |
|---|---|---|---|
| 1–11 | 2.5 → 7 | pip-audit: the runner's own old `pip`/`setuptools` | passed (pytest, ruff, mypy green) |
| 12–22 | fake-LLM removal (`51cf6b9`) → Phase 10 | pytest: coverage under 80 % | passed: Phase 10 (`327196f`) reproduced locally, 217 passed, 0 failed, coverage 66 % |
| 23–27 | 11 → 12 | pytest: coverage, plus real failures | Phase 11 (`6a17966`) reproduced: 230 passed, **1 failed** (metrics test on CI's empty DB), **7 skipped** (needed a real run), coverage 68 %; Phase 12 also had the delete test that needed MiniLM |
| 28–29 | CI fixes | pip-audit (`setuptools` 65.5 on Python 3.11) | passed |

Fixed: pip and setuptools upgraded in CI (run 30); seeded real run for the read-endpoint tests (run 28); embedder-agnostic
delete test (run 28); coverage split D-025 (run 32). Only the Phase 10 and Phase 11 commits were reproduced; the other causes
come from GitHub's per-step results (full logs need a login). Old commits keep their ❌: re-running them uses their old CI file.

## Phase 16: Security hardening (2 days) 🟡 26/27 boxes ticked; `/health` latency during a run left
- [x] Walked through [SECURITYCHECK.md](SECURITYCHECK.md): 26 of 27 boxes ticked, each with its evidence
- [x] Automated: `tests/integration/test_security.py` (every route needs a key, CORS, oversized query, binary upload
  and path-like filename, canary secrets searched in logs/responses/stored rows of a run, provider key and org-id
  redaction at every DB write); `tests/live/test_injection_live.py` (passed on real Groq 2026-12-15); SSRF, auth,
  rate limit and upload limits were already tested
- [x] Git history scanned (36 commits): no real provider key ever committed, `.env` never committed
- [x] Fixed: logging setup was never called (no JSON logs, no redaction at run time); uvicorn access log now redacts a
  key in the URL; Groq keys and org ids redacted in logs and in stored error text; ports bound to 127.0.0.1;
  containers read-only with root-owned code; API container runs offline from Hugging Face; README data-flow section;
  90-day retention documented
- [x] `.env` placeholders for `API_KEY` and `POSTGRES_PASSWORD` replaced; DB role password changed in the dev and stack databases; the placeholder API key revoked (401 `KEY_REVOKED`)
- [x] Groq org id scrubbed from the 111 rows written before the fix (runs, warnings, events, traces, LLM-call errors)
- [ ] `/health` < 300 ms while a run executes: 30 checks so far (29 during run `53ac1f2f`, max 41 ms; 1 during `3c3c9581`, 11 ms); a full-run series is still to measure
- **Gate:** all security tests green ✅; checklist 26/27 (the `/health`-during-a-run check needs a real run); README states what data leaves the machine ✅

## Phase 17: Benchmark and evaluation (4 days) 🟡 tooling and question set done; runs in progress
- [x] 15 queries in `benchmarks/queries.yaml`, written before any run, then cut to **9** (3 per type: q01–q03, q10–q15)
  on 2026-12-15 to fit the free tier, before any result was used. Three first drafts were replaced because the dev database showed they had been run while tuning
  (Mixpanel/Amplitude/Heap, Linear/Jira/Asana, EU AI Act); none of them has a prior run in either database
- [x] Config freeze: the benchmark stores code commit (last commit touching the pipeline), prompt versions, models and
  thresholds; a resume on a different config is refused; uncommitted pipeline changes block a start
- [ ] Tag the frozen commit
- [x] `benchmarks/run_benchmark.py`: sequential, resumable across days (`--resume`, `--max-runs`); a run stopped by
  Groq's daily cap is not recorded and re-runs next time; every other outcome, failures included, is recorded
- [ ] Run all 9 for real (~3 a day on the free tier: about 3 days); keep the DB dump (`pg_dump`). A first benchmark
  (`7a06b6e4`, 15 questions) was cancelled after 1 completed run when the set was cut; its results are not used
- [ ] Time 3 manual baselines (q01, q10, q13) **before** reading their pipeline output; record with `--baseline`
- [x] `benchmarks/spot_check.py`: fixed-seed stratified sample (≥ 10 per status, 50 total) to CSV, import labels to
  `claim_labels`; the CSV shows the claim and its supporting passages, not the model's rationale
- [ ] Label the ~50 claims (owner)
- [x] `benchmarks/report.py` → `results.md`: Wilson 95 % intervals, per-status and weighted grounding, first-pass and
  final pass rates, "not measured" instead of estimates; checked on 3 real past runs (temporary benchmark row, deleted)
- [x] `benchmarks/stats.py` unit-tested (Wilson matches EVALUATION.md's 45/50 example; sampling reproducible)
- [ ] Generate `benchmarks/results.md` from the real benchmark
- **Gate:** [EVALUATION.md](EVALUATION.md) protocol fully followed; `results.md` contains real numbers with n, date, models and caveats

## Phase 18: Polish and portfolio (3 days)
- [ ] README: architecture diagram, demo GIF or 3-minute video, **real** metrics, limitations
- [ ] Final clean-machine test; tag `v1.0.0`
- [ ] Resume bullet, LinkedIn entry and GitHub description using only measured numbers
- [ ] Rehearse the pitch and limitation answers ([INTERVIEW_GUIDE.md](INTERVIEW_GUIDE.md))
- **Gate:** [Definition of Done](PROJECT_SPECS.md) fully ticked

---

## Optional (after v1.0; details in [EXTENSIONS.md](EXTENSIONS.md))
- [ ] X1 n8n weekly-brief scheduler
- [ ] X2 trained verifier · X3 learned confidence calibrator (MLflow + DVC)
- [ ] Search cache, auto-index reports, Celery/Redis workers, webhooks, judge calibration report

## Daily routine
1. Pick one checkbox. 2. Test first for pure logic. 3. `pytest -q`. 4. Commit small. 5. Tick it here.

## Risk watchlist

| Risk | Early warning | Response |
|---|---|---|
| Behind schedule | A gate slips > 2 days | Cut from the "cut first" list |
| API cost creeping | Cost per run > $0.60 | Fast model for extraction; lower `top_k` / `max_subqueries` |
| Judge unreliable | Spot-check accuracy < 85 % | Tighten prompts; more deterministic checks; consider X2 |
| Poor search results | Many `low_confidence` claims | Better decomposition; `include_domains`; fallback queries |
| Docker pain on Windows | Slow builds or permission errors | Named volumes; WSL2 backend; CPU-only torch |
| An agent phase drags on | > 1.5× its estimate | Freeze scope to the listed tests; log extras in the backlog |

## Decisions log

| Date | Decision | Status |
|---|---|---|
| 2026-11-26 | Build as a code-first LangGraph agentic system, not n8n | Recommended default |
| 2026-11-26 | V1 is API-based (Claude + Tavily + pretrained embeddings); training is optional | Recommended default |
| 2026-11-26 | Plan expanded to 19 phases; one phase per agent, each gated by its own tests | Chosen by Pratik |
| 2026-12-12 | Docs v1.1: chunk 250/40, `K#` claim refs, canonical claims, HG6/HG7, `run_events`, queueing, no-progress guard | Accepted (see [DECISIONS.md](DECISIONS.md)) |
| _open_ | Add a trained verifier/calibrator after v1.0? | See [EXTENSIONS.md](EXTENSIONS.md) |
| _open_ | Add the n8n scheduler wrapper? | See [EXTENSIONS.md](EXTENSIONS.md) |
