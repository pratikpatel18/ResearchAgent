# DECISIONS.md: Design decision records

> v1.1 · One short record per decision: context → decision → consequence. Add a record whenever you change something that another doc depends on. Interview answers to "why did you…?" come from here.

| ID | Date | Title | Status |
|---|---|---|---|
| D-001 | 2026-11-26 | Code-first LangGraph system, not n8n | Accepted |
| D-002 | 2026-11-26 | V1 uses APIs + pretrained embeddings; training optional | Accepted |
| D-003 | 2026-12-12 | Chunk size 250/40 to fit the embedding model | Accepted |
| D-004 | 2026-12-12 | Internal chunks copied into each run | Accepted |
| D-005 | 2026-12-12 | Different time periods are not conflicts | Accepted |
| D-006 | 2026-12-12 | One canonical claim per cluster; `K#` refs | Accepted |
| D-007 | 2026-12-12 | Batched judging and a cluster cap | Accepted |
| D-008 | 2026-12-12 | Gates HG6 (provenance) and HG7 (calibration); paraphrase-aware HG5 | Accepted |
| D-009 | 2026-12-12 | No-progress guard replaces the 3-score oscillation guard | Accepted |
| D-010 | 2026-12-12 | Queue runs up to a limit, then 429 | Accepted |
| D-011 | 2026-12-12 | CPU work off the event loop; async DB | Accepted |
| D-012 | 2026-12-12 | Persist SSE events in `run_events` | Accepted |
| D-013 | 2026-12-12 | No direct page fetching in the MVP | Accepted |
| D-014 | 2026-12-12 | Dashboard polls; SSE is for API clients | Accepted |
| D-015 | 2026-12-12 | SDK structured-output and temperature support; provider switched to Gemini | Closed |
| D-016 | 2026-12-12 | Golden draft-1 coverage is 0.667 by the template rule, not 0.60 | Accepted |
| D-017 | 2026-12-12 | Identical text on different sources is kept and marked, not dropped | Accepted |
| D-018 | 2026-12-12 | Two values conflict only if subject, period and qualifiers (volume, billing cadence, per-unit rate) match | Accepted |
| D-019 | 2026-12-12 | Conflicting claims may cite their contradicting sources; Synthesis enforces citation, label and conflict rules in code | Accepted |
| D-020 | 2026-12-12 | Claims cluster on subject word-containment and a date-like predicate family; the SDK's httpx2 errors count as transient | Accepted |
| D-021 | 2026-12-12 | A single dissenting source does not override a majority of three or more independent sources | Accepted |
| D-022 | 2026-12-12 | No fake LLM, no fake search results, no scripted responders; phase gates are real runs | Accepted |
| D-023 | 2026-12-13 | Groq as the working LLM provider; API core design notes | Accepted |

---

**D-003 Chunk size.** *Context:* `all-MiniLM-L6-v2` truncates input at 256 word-pieces; 500-token chunks were only half embedded, weakening retrieval, dedupe, clustering and the citation support test. *Decision:* 250-token chunks, 40 overlap, counted with the embedding tokenizer. *Consequence:* about twice as many chunks; extraction batches grow to 10 chunks per call. Alternative kept in reserve: a 512-token model such as `bge-small-en-v1.5` (also 384-d).

**D-004 Internal chunk copies.** *Context:* persistent internal chunks had no `chunk_ref`, so they could not be cited; deleting a document would also erase old reports' evidence. *Decision:* each run copies retrieved internal chunks as run-scoped rows with `origin_chunk_id`. *Consequence:* a little duplicated text; full audit trail kept.

**D-005 Time periods.** *Context:* the flagship query is about price *changes*; "$49 in 2025" vs "$59 in 2026" would have been flagged as a conflict. *Decision:* clusters are split by explicit period; a missing period counts as compatible. *Consequence:* changes over time are reported as changes; a few false conflicts remain when periods are missing, which is the safer error.

**D-006 Canonical claims.** *Context:* the same fact extracted from several chunks gave duplicate rows. *Decision:* one canonical claim per cluster, split when values disagree; claim refs use `K#` to avoid confusion with `S#-C#`. *Consequence:* a cleaner claim table and simpler gates.

**D-007 Batched judging.** *Context:* one judge call per cluster could reach 60 calls, far above the 10–25 estimate and the cost target. *Decision:* 5 clusters per judge call, at most 25 clusters per run (warning `claims_truncated`). *Consequence:* about 10–20 calls per typical run.

**D-008 Extra gates.** *Context:* synthesis could cite a real but irrelevant chunk and pass HG2; labels could disagree with claim status; HG5 used exact text matching. *Decision:* HG6 (citations ⊆ the claim's supporting evidence), HG7 (label = weakest claim status), HG5 by `claim_refs` plus cosine ≥ 0.85. HG1 now targets free-text fields, since the schema already forces statement citations. *Consequence:* stronger guarantees, all still deterministic.

**D-009 No-progress guard.** *Context:* the guard needed 3 non-improving scores, so at the default cap of 3 it could never fire before the cap. *Decision:* stop when a revision gains less than `MIN_SCORE_GAIN` (0.01). *Consequence:* saves a wasted third iteration.

**D-010 Queueing.** *Context:* the API docs both queued runs and rejected them at the concurrency cap. *Decision:* up to `MAX_CONCURRENT_RUNS` running and `MAX_QUEUED_RUNS` queued; beyond that `429 TOO_MANY_RUNS`.

**D-011 Event loop.** *Context:* embeddings and FAISS are CPU-bound and synchronous; in-process runs would stall SSE and `/health`. *Decision:* `asyncio.to_thread` for CPU work, SQLAlchemy async + asyncpg, one Uvicorn worker. *Consequence:* the API stays responsive during runs.

**D-012 Persisted events.** *Context:* `Last-Event-ID` needs stable ids that survive a restart. *Decision:* store events in `run_events` with a per-run `seq`.

**D-013 No direct fetching.** *Context:* fetching pages adds SSRF risk and work. *Decision:* use Tavily `raw_content`; SerpAPI fallback is snippet-only with a warning. *Consequence:* thinner evidence during fallback, documented as a limitation; a fetcher is a V1.5 option.

**D-014 Dashboard polling.** *Context:* Streamlit handles SSE poorly. *Decision:* the dashboard polls `/trace?since_step` every 2 s; SSE stays for API clients. *Consequence:* SSE leaves the demo's critical path.

**D-015 SDK capabilities (closed 2026-12-12).** Provider switched from Anthropic to **Gemini** (no Anthropic key available; `llm_client` hides the provider, P7). SDK: `google-genai`. Verified in Phase 0: JSON-schema structured output works (`response_mime_type="application/json"` + `response_schema`); `temperature=0` is accepted, so `LLM_SEND_TEMPERATURE=true`. Models usable by this key: `gemini-4-hydrogen` (main), `gemini-3.5-flash-lite` (fast). `gemini-2.5-*` return 404 for new users; `gemini-3.8-flash` gave a transient 503. Pin the SDK version after install. Docs elsewhere still say "Claude/anthropic"; read as "the configured LLM".

**D-016 Golden coverage figure.** *Context:* WALKTHROUGH §8-9 quotes a draft-1 coverage ratio of 0.60, but REPORT_TEMPLATES' rule (sections present or listed + sub-queries with a statement, over required sections + sub-queries) gives 4/6 = 0.667 for that draft. *Decision:* keep the fixtures as written (`expected_critique_1.json` still says completeness 0.60, overall 0.710) and treat 0.60 as illustrative; the golden test asserts only `coverage < 1.0` for draft 1 and `== 1.0` for draft 2. *Consequence:* Phase 6 recomputes the ratio in code; if it uses the template rule, update `expected_critique_1.json` (completeness 0.667 -> overall 0.7168) and this record.

**D-017 Exact duplicates.** *Context:* AGENTS §3 says "drop exact `content_hash` duplicates", but WALKTHROUGH S7 is a word-for-word copy of S3 that must survive with `duplicate_of = S3` so the independence filter can collapse it. *Decision:* exact duplicates are dropped only inside one source (same URL, also across sub-queries); identical text on a different source is kept and marked `duplicate_of` (cosine > 0.95). *Consequence:* syndicated copies reach Verification as evidence candidates that count once.

**D-018 Qualifier-aware conflicts.** *Context:* the first live run flagged 8 of 15 claims as conflicting: Mixpanel Growth at 5M events billed yearly ($438), billed monthly ($613) and 20M events ($1,635) are different products, and a per-1,000-events rate was compared with a monthly price. *Decision:* values disagree only when subject, predicate family, period and qualifiers match (other quantities in the text and billing cadence; a missing qualifier is unknown, not different), and a per-unit rate is never comparable to a billing-period price. Conflict groups are built across text clusters on that rule. *Consequence:* the second live run showed 3 conflicts of 13, all real source disagreements. *Limit:* qualifiers come from the claim text, so an extractor that drops the volume from a claim can still produce a false conflict.

**D-019 Citing both sides of a conflict.** *Context:* AGENTS §4 limits `allowed citations` to chunks that support a claim. A lone conflicting claim (one claim, contradicted by a passage that is not itself a claim) could then never show its second value without breaking HG6. *Decision:* for `conflicting` claims only, `allowed_citations` also contains the chunks that contradict it, and the claim table shows them as `contradicted by S10-C1 ($576)`. Synthesis also re-checks its own draft in code: it drops statements built on unknown or unsupported claims, removes citations outside the claims' allowed set, sets each label to the weakest claim status, adds a `ConflictNote` for any conflicting claim the writer left out, trims the summary to 150 words, and removes sections outside the template. Each repair is returned as a `synthesis_fix` warning. *Consequence:* HG3, HG5, HG6 and HG7 hold by construction for Synthesis output; the Critique Agent still checks them independently. *Limit:* the entity for per-competitor sections is the first word of the claim subject.

**D-020 Hand-check fixes.** *Context:* a live regulatory query returned the same fact (Annex III applies from 2 December 2027) as 5 separate claims because subjects ("Annex III systems", "EU AI Act Annex III high-risk systems") and predicates ("compliance deadline", "application date", "effective date") were compared for exact equality. A live timeout also escaped as a crash because google-genai raises `httpx2` errors, not `httpx` ones. *Decision:* subjects match when one's content words (minus generic words) are contained in the other's; predicates containing a date-like word share one family; `httpx2.TransportError` is transient and falls back like a 503. *Consequence:* 12 claims became 16 distinct ones on the same query. *Limits:* a claim naming two facts ("Annex III Dec 2027 and Annex I Aug 2028") still gets partial support from passages that state only one; "founded" and "incorporated" still do not cluster; a lone stale source can turn a 4-source claim into `conflicting` (spec behaviour, left unchanged).

**D-021 Majority rule.** *Context:* on the AI Act query, one outdated page (August 2026) made the 4-source claim "Annex III applies from 2 December 2027" `conflicting` at 0.40. *Decision:* when a claim has at least 3 independent supporting sources and exactly 1 independent dissenting source, it stays `verified` (dissent is recorded in the rationale, cited as an allowed citation, shown to the writer as `dissent from S9-C2 (value)`, and costs 0.05 confidence). Two sources against one, or any 2+ dissenters, is still `conflicting`. A value-sibling counts as a dissenter only if its value truly disagrees and it is not itself outvoted. *Consequence:* a lone minority claim (the stale value) is still marked `conflicting` on its own. *Limit:* the thresholds (3 and 1) are untuned; a coordinated set of copies from one publisher group counts as one source.

**D-022 No fake data.** *Context:* from Phase 2 the agent tests ran on a `FakeLLM`, a fake searcher, scripted responders and hand-written WALKTHROUGH fixtures. The owner ruled this out: a test that passes on scripted model output proves the plumbing, not the system. *Decision:* deleted `tests/fakes.py`, `tests/chain_world.py`, `tests/fixtures/golden/`, the Retrieval, Verification, Synthesis and Critique agent tests, `test_llm_client.py` (scripted backend), `test_web_search.py` (mocked Tavily/SerpAPI), `test_golden.py` and the Phase 7 integration chain. What remains: pure-function tests on small hand-built inputs (no LLM, no search), real-Postgres tests, and `tests/live/`, which runs the real chain (real Gemini, Tavily/SerpAPI, MiniLM, Postgres) on two real queries and asserts invariants, never exact model output. Live tests are excluded by default (`pytest -m live` runs them). *Consequences:* (1) a default `pytest` run no longer exercises the four LLM agents (agent coverage 0% there, whole-repo 54%); the coverage gate can only be met by the live run; (2) retry, fallback, budget and schema-repair logic in `llm_client.py` has lost its automated tests, because those paths need injected failures; (3) nothing can be verified while the Gemini quota is exhausted; (4) CI (Phase 15) will need API keys or will run pure tests only. *Not removed:* the injection probe `scripts/live_injection.py` (hostile payloads against the real model; adversarial inputs, not research results) and the inline report in `test_citation_checker.py` (hand-built input to a pure function).

**D-023 Groq provider and API core.** *Context:* the Gemini free tier (20 requests/day/model) and its 503s blocked every live check. *Decision:* `LLM_PROVIDER=groq` (OpenAI-format chat over httpx; Gemini stays selectable). gpt-oss models need `reasoning_effort=low` (default reasoning returned empty JSON / HTTP 400); `retry-after` is honoured; 6 attempts instead of 3; a fallback model after repeated transient failures; `TokenThrottle` (`LLM_TPM_LIMIT`) keeps calls under the 8,000 tokens/minute per-model cap; `parse_model` unwraps JSON objects a model returns inside strings. API core (Phase 10): `api.main:app` is a module-level `create_app()` (the factory takes injected settings and run service for tests); every error uses the section 3 envelope; the 1 MB JSON body cap trusts `Content-Length`; `GET /research` builds its SQL from constant fragments with every value bound, so the `f"SELECT` grep in SECURITYCHECK matches four lines that are not injectable. *Consequence:* a run takes about 6 minutes on the free tier and the daily 200,000-token cap per model limits live testing. `PRICE_*` is unset, so cost reads $0. *Limit:* `/health` reports FAISS only as "ready" until Phase 12.
