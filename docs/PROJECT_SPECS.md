# PROJECT_SPECS.md: What we are building and why

> v1.1 · Source of truth for **scope, requirements and success criteria**. How it is built: [ARCHITECTURE.md](ARCHITECTURE.md).

## Table of contents
1. Executive summary · 2. Problem · 3. Goals and non-goals · 4. Users · 5. Demo use case · 6. Requirements · 7. Tech stack · 8. Configuration · 9. Quality model · 10. Success metrics · 11. Cost and performance budget · 12. Risks · 13. Assumptions and constraints · 14. Limitations · 15. Roadmap · 16. Definition of Done · 17. Glossary

---

## 1. Executive summary

| Item | Value |
|---|---|
| Name | Multi-Agent Research & Report Generation System |
| Repo | `multi-agent-research` |
| Type | Backend-heavy AI/ML engineering portfolio project with a demo UI |
| Input | A natural-language research question or business topic |
| Output | A structured, citation-backed report with confidence labels, a conflict appendix and a full agent trace |
| Value proposition | Cut research-report turnaround from hours to minutes while making every claim auditable to its source |
| Core technique | 4 specialised agents + RAG grounding + cross-source verification + capped self-critique loop |

## 2. Problem

**Business problem.** Analyst-heavy teams (consulting, finance, sales, product, compliance) repeat one loop: question → multi-source search → cross-check → write-up → review. It takes hours to days per report, scales linearly with headcount, and quality depends on the author.

**Trust gap.** One LLM call can write the report but hallucinates, cannot cite, and cannot judge freshness. The question is *"can you trust it enough to act on it?"*

| Domain | Real-world equivalent |
|---|---|
| Consulting | First-draft market and competitor research tools |
| Finance | Earnings-call / filings / news summarisers |
| Sales | Account-research agents before calls |
| Legal / compliance | Clause-vs-regulation cross-verification |

## 3. Goals and non-goals

| ID | Goal (priority order) | Target |
|---|---|---|
| G1 | **Groundedness** | 100 % of statements carry a valid citation (hard gate) |
| G2 | **Verification** | Every included claim carries the correct status label (HG7); ≥ 90 % of spot-checked claims grounded |
| G3 | **Self-correction** | Measurable score lift between draft 1 and final |
| G4 | **Speed** | p50 < 4 min vs ≈ 2 h manual |
| G5 | **Transparency** | Complete trace for every run |
| G6 | **Structured output** | 100 % schema-valid reports |
| G7 | **Measurability** | Benchmark harness yields the four resume metrics |
| G8 | **Reproducible deploy** | `docker compose up -d --build` works on Windows 11 |

**Non-goals:** generalising to every research domain · training/fine-tuning in V1 (optional, see [EXTENSIONS.md](EXTENSIONS.md)) · certified fact-checking · multi-tenant SaaS (billing, orgs, SSO) · real-time collaborative editing · paywalled or login-gated scraping · mobile app · non-English reports · image/scan/OCR ingestion.

## 4. Users

| Persona | Need | Usage |
|---|---|---|
| **Priya**, competitive analyst (primary) | Weekly competitor pricing/feature updates | Submits in Streamlit, reviews conflicts, exports |
| **Rahul**, sales rep | 5-minute prep before a call | Enters a company; reads funding, news, pain points |
| **Meera**, compliance associate | First-draft regulatory summary | Submits regulation query; audits citations |
| **Dev**, integrator | Research inside CRM/email flows | Calls `POST /research`, parses JSON |
| Interviewer (meta) | Judge engineering depth in 10 minutes | Watches live trace, reads benchmark |

## 5. Demo use case

**Primary (polished): Competitor Intelligence Briefs.** *"Research our top 3 competitors' recent pricing changes in the SaaS analytics space."* It is naturally multi-source, facts often conflict (15 % vs 10 %), it needs sub-query decomposition, and it is easy to explain.

| `report_type` | Use case | Sections |
|---|---|---|
| `competitor_brief` (default) | Competitor intelligence | exec summary · findings per competitor · pricing comparison table · confidence notes · sources |
| `sales_call_prep` | Account research | exec summary · company overview · funding history · recent news · likely pain points |
| `regulatory_summary` | Compliance first draft | exec summary · applicable regulations · obligations · effective dates · open questions |

`report_type` selects a **section template + prompt variant**. The graph is identical for all types.

## 6. Requirements

### 6.1 Functional

| ID | Requirement |
|---|---|
| FR-01 | Accept a natural-language query via API and UI |
| FR-02 | Decompose the query into sub-queries |
| FR-03 | Gather sources from web search (Tavily, SerpAPI fallback) **and** the internal FAISS index |
| FR-04 | Chunk, embed, dedupe and rank retrieved content with source metadata |
| FR-05 | Extract atomic factual claims |
| FR-06 | Verify each claim across ≥ 2 **independent** sources; assign status + confidence |
| FR-07 | Mark contradictions `conflicting` and carry **both** positions forward |
| FR-08 | Draft a Pydantic-valid report with inline `[S#-C#]` citations |
| FR-09 | Score the draft on the rubric and enforce hard gates |
| FR-10 | Loop back to synthesis with targeted feedback, capped at `options.max_iterations` (default `MAX_REVISIONS` = 3, range 1–5); stop early when a revision gains less than `MIN_SCORE_GAIN` |
| FR-11 | At the cap, return the best revision labelled `best_effort` |
| FR-12 | Persist traces, sources, claims, revisions, critiques and metrics in PostgreSQL |
| FR-13 | Stream live agent progress to the dashboard (SSE, polling fallback) |
| FR-14 | Export the report as JSON, Markdown and DOCX |
| FR-15 | Ingest internal documents (`.txt .md .pdf .docx`) into FAISS |
| FR-16 | Benchmark harness producing the four metrics |
| FR-17 | Deterministic citation checker validates every citation |
| FR-18 | Cancel an in-flight run |
| FR-19 | Record manual spot-check labels per claim |

### 6.2 Non-functional

| ID | Category | Requirement |
|---|---|---|
| NFR-01 | Performance | p50 ≤ 4 min, p95 ≤ 8 min (3 sub-queries) |
| NFR-02 | Cost | Per-run cap `RUN_MAX_COST_USD` (default 1.00); abort with partial result |
| NFR-03 | Reliability | Retry transient errors ×3 with backoff; fall back to the second search provider |
| NFR-04 | Determinism | Judge prompts are rationale-first with strict schemas and one repair retry; temperature is not sent by default (`LLM_SEND_TEMPERATURE=false`; confirm the pinned SDK's behaviour in Phase 0); model, prompt version and config stored per run |
| NFR-05 | Observability | JSON logs; per-agent timing, tokens, cost |
| NFR-06 | Testability | ≥ 80 % coverage on agents/tools/graph with mocked LLM; CI < 5 min |
| NFR-07 | Portability | Windows 11 + Docker Desktop; Linux compatible |
| NFR-08 | Security | See [SECURITYCHECK.md](SECURITYCHECK.md) |
| NFR-09 | Maintainability | Type hints; ruff + mypy clean; each agent ≲ 300 LOC |
| NFR-10 | Extensibility | New tool/agent = register a node or tool; no unrelated changes |
| NFR-11 | Auditability | Any claim verifiable in ≤ 30 s via citation → excerpt → URL |

## 7. Tech stack and rationale

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | LLM tooling ecosystem |
| Orchestration | **LangGraph** | Explicit graph, typed state, conditional edges, ideal for the critique loop |
| LLM | **Claude** (Anthropic API) behind one `llm_client` | Strong reasoning and structured output; provider is swappable |
| Embeddings | `all-MiniLM-L6-v2` (384-d) | Free, local, CPU-fast; its 256 word-piece input limit sets the chunk size |
| Vector store | **FAISS** `IndexFlatIP` on normalised vectors | Embedded, zero-ops, exact search is fine at this scale |
| Search | **Tavily** (+ SerpAPI) | Clean LLM-ready content; fallback for resilience |
| Backend | **FastAPI** + Uvicorn | Async, OpenAPI, Pydantic-native |
| DB | **PostgreSQL 16** (+ SQLAlchemy 2 async with asyncpg, Alembic later) | Relational integrity for claim ↔ evidence ↔ chunk; JSONB for flexible payloads |
| UI | **Streamlit** | Fastest path to a live-trace demo |
| Validation | **Pydantic v2** | Enforces report shape |
| Packaging | **Docker Compose** | One-command stack |
| CI | **GitHub Actions** | Mocked-LLM tests on every push |
| Testing | pytest, pytest-asyncio, respx | Deterministic, no API spend |

## 8. Configuration (`.env`, read by `config.py`)

Never commit `.env`. Startup fails fast if a required variable is missing.

| Variable | Req. | Default | Meaning |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | ✅ | n/a | LLM access |
| `LLM_MODEL` | ✅ | `claude-sonnet-5-5` | Judging, synthesis, critique |
| `LLM_MODEL_FAST` | ✅ | `claude-haiku-5-5` | Decomposition, claim extraction |
| `PRICE_IN_PER_MTOK` / `PRICE_OUT_PER_MTOK` | | 0 | Main-model USD per 1M tokens (fill from pricing page) |
| `PRICE_FAST_IN_PER_MTOK` / `PRICE_FAST_OUT_PER_MTOK` | | 0 | Fast-model prices |
| `TAVILY_API_KEY` | ✅ | n/a | Web search |
| `SERPAPI_API_KEY` | | n/a | Fallback search |
| `POSTGRES_HOST/PORT/DB/USER/PASSWORD` | ✅ | `localhost`/5432/`research`/`research`/n/a | DB (`postgres` host inside Compose) |
| `API_KEY` | ✅ | n/a | Seeds the first hashed API key |
| `EMBEDDING_BACKEND` | | `sentence_transformers` | `sentence_transformers` (real model, needs `pip install -e ".[embeddings]"`) or `hash` (offline fake for tests/demos) |
| `EMBEDDING_MODEL` | | `sentence-transformers/all-MiniLM-L6-v2` | Embeddings (max input 256 word-pieces) |
| `LLM_SEND_TEMPERATURE` | | false | Send temperature via `extra_body` (only if your model accepts it) |
| `FAISS_INDEX_PATH` | | `./data/faiss/internal.index` (`/data/faiss/...` in Docker) | Persistent index |
| `HF_HOME` | | `/data/hf_cache` (set in Compose) | Model cache, writable by the non-root container user |
| `CHUNK_SIZE_TOKENS` / `CHUNK_OVERLAP_TOKENS` | | 250 / 40 | Chunking; counted with the embedding model's tokenizer so every chunk is embedded whole |
| `TOP_K_PER_SUBQUERY` | | 8 | Chunks kept per sub-query |
| `MAX_SUBQUERIES` | | 5 | Decomposition cap |
| `MIN_INDEPENDENT_SOURCES` | | 2 | Verification threshold |
| `MAX_CLAIMS` | | 60 | Claim-extraction cap |
| `EXTRACT_CHUNKS_PER_CALL` | | 10 | Chunks per extraction call |
| `MAX_CLAIM_CLUSTERS` | | 25 | Claim clusters judged per run |
| `JUDGE_CLUSTERS_PER_CALL` | | 5 | Clusters batched into one judge call |
| `CRITIQUE_PASS_THRESHOLD` | | 0.80 | Pass score |
| `MAX_REVISIONS` | | 3 | Default loop cap (requests may set `options.max_iterations` 1–5) |
| `MIN_SCORE_GAIN` | | 0.01 | Stop when a revision improves the score by less than this |
| `RUN_TIMEOUT_SECONDS` | | 600 | Wall-clock limit |
| `RUN_MAX_COST_USD` | | 1.00 | Budget guard |
| `RATE_LIMIT_PER_MINUTE` | | 10 | Per-key POST throttle |
| `MAX_CONCURRENT_RUNS` | | 2 | Global running-run cap |
| `MAX_QUEUED_RUNS` | | 5 | Runs waiting for a slot; beyond this → `429 TOO_MANY_RUNS` |
| `MAX_UPLOAD_MB` | | 10 | Document upload limit |
| `ALLOW_QUERY_API_KEY` | | false | Permit `?api_key=` for SSE |
| `TRACE_FULL_PROMPTS` | | false | Debug-only full prompt storage |
| `LOG_LEVEL` | | INFO | Logging |

## 9. Quality model: how "trust" is defined

**Claim statuses**

| Status | Definition | In the report |
|---|---|---|
| `verified` | ≥ 2 independent supporting sources, no contradiction | Stated plainly with citations |
| `low_confidence` | 1 supporting source | Included with an explicit hedge |
| `conflicting` | Independent sources disagree beyond ±2 % | **Both** values with sources; listed in Confidence Notes |
| `unsupported` | No chunk entails the claim | **Dropped**; logged |

**Independent source:** different registrable domain **and** not near-duplicate content (cosine > 0.95) **and** different publisher group (YAML list of wire services/parents).

**Hard gates:** HG1 no uncited facts anywhere · HG2 every citation ID resolves · HG3 every conflict shown with both positions · HG4 schema valid · HG5 no `unsupported` claim (paraphrases included) · HG6 every citation comes from the evidence of the statement's own claims · HG7 every confidence label matches its claims' status. **Rubric weights:** factual grounding 0.35 · completeness 0.25 · source coverage 0.20 · confidence calibration 0.10 · clarity 0.10. **Pass = score ≥ 0.80 AND no gate failed.**

## 10. Success metrics

Benchmark 15–20 queries (≈12 competitor, 4 sales prep, 3 regulatory). Full protocol: [EVALUATION.md](EVALUATION.md).

| Metric | Target | Measured by |
|---|---|---|
| Time per report | < 4 min vs ~2 h manual (3 hand-timed queries) | `duration_ms` vs stopwatch |
| Source coverage | ≥ 5 independent sources/report | `report_citations` |
| First-pass critique rate | ≥ 50 % (report both numbers) | `critiques` |
| Factual accuracy | ≥ 90 % of ~50 spot-checked claims grounded (report the 95 % interval) | `claim_labels` |
| Score lift | Positive, draft 1 → final | `critiques` |
| Cost per report | < $0.60 mean | `llm_calls` |
| Revisions used | ≤ 1.5 mean | `research_runs.iterations_used` |

**Rule:** only harness-produced numbers go on the resume.

## 11. Cost and performance budget (estimates; replace with measured values)

| Item | Estimate |
|---|---|
| LLM calls per run | ~10–20 typical, ≤ ~35 with repairs (judge calls batched) |
| Tokens per run | ~40k–150k |
| Search calls per run | 3–8 |
| Cost per run | < $0.60 typical, < $1.00 hard cap |
| 20-query benchmark | ≈ $10–20 |
| Latency levers | Parallel sub-queries; batched claim calls; fast model for extraction; search cache (V1.5) |

## 12. Risks

| # | Risk | L | I | Mitigation |
|---|---|---|---|---|
| R1 | LLM judge shares generator blind spots | H | M | T=0, deterministic citation checker, manual spot-check, documented limitation, optional trained verifier |
| R2 | Poor search results bound quality | H | H | Decomposition, two providers, low-confidence tagging |
| R3 | Expensive / infinite loops | M | H | Loop cap, timeout, USD budget, no-progress guard |
| R4 | Claim extraction misses or over-splits | M | M | Few-shot prompts, fixture tests |
| R5 | Syndicated copies fake independence | M | H | Near-duplicate detection + publisher groups |
| R6 | Prompt injection via web pages | M | H | Untrusted delimiters, no side-effect tools, schema validation, injection test |
| R7 | API rate limits / outages | M | M | Backoff, fallback provider, partial-result mode |
| R8 | Scope creep | H | M | One use case, priorities, never-cut list |
| R9 | Windows/Docker path & line-ending issues | M | L | `.gitattributes`, named volumes |
| R10 | Unverifiable resume numbers | M | H | Benchmark is mandatory |
| R11 | CPU work blocks the API event loop (SSE/health stall) | M | M | Embeddings/FAISS via `asyncio.to_thread`; async DB driver; `/health` latency test |
| R12 | Spec gaps discovered mid-build | M | M | [WALKTHROUGH.md](WALKTHROUGH.md) golden example; [DECISIONS.md](DECISIONS.md) log |

## 13. Assumptions and constraints

Internet and valid Anthropic + Tavily keys available · English reports · single-user demo scale · the internal KB may be empty (web-only must work) · student budget (API cost matters) · Windows 11 dev machine · single developer, so simple explainable designs win.

## 14. Limitations

LLM-as-judge ≠ certified fact-checker · verification measures agreement not truth · search quality bounds everything · independence is heuristic · critique adds latency/cost · no images/scans in v1 · in-process execution loses runs on restart.

## 15. Roadmap

| Phase | Scope | Outcome |
|---|---|---|
| **MVP** | 4 agents, loop, web + FAISS, Pydantic report, `/research`, Postgres traces, Docker | End-to-end pipeline |
| **V1** | Streamlit live trace, citation map UI, exports, benchmark, CI | Demo + resume metrics |
| **V1.5** | Upload UI, other report types, SSE polish, search cache, auto-index reports | Multi-use-case credibility |
| **V2** | Celery/Redis, webhooks, judge benchmarking, cost dashboard, fact-check API | Production-style hardening |
| **Optional** | n8n scheduler, trained verifier/calibrator ([EXTENSIONS.md](EXTENSIONS.md)) | ML depth |

## 16. Definition of Done

- [ ] `docker compose up -d --build` starts API, DB, dashboard on a clean Windows 11 machine
- [ ] `POST /research` returns a schema-valid report with 100 % cited statements
- [ ] Conflict scenario shows both values (demo fixture exists)
- [ ] Critique loop triggers on a seeded weak draft and stops at the cap when forced
- [ ] Streamlit shows live steps and clickable citations
- [ ] Benchmark ≥ 15 queries done; metrics in `benchmarks/results.md`
- [ ] CI green (ruff, mypy, unit + integration tests with mocked LLM)
- [ ] README has real metrics (no placeholders)
- [ ] Security checklist passed ([SECURITYCHECK.md](SECURITYCHECK.md))
- [ ] Limitations and architecture diagram in README
- [ ] 3-minute demo video/GIF recorded

## 17. Glossary

| Term | Meaning |
|---|---|
| Agent | LLM node with a narrow role, prompt and tool set |
| RAG | Retrieval-Augmented Generation: ground output in retrieved text |
| Chunk | ~250-token passage with ID like `S3-C2` (source 3, chunk 2) |
| Claim | Atomic checkable fact (`K7`; the `K` prefix avoids confusion with chunk IDs) |
| Canonical claim | The single claim kept per cluster; other extractions of the same fact become its evidence |
| Independent source | Differs in domain, content and publisher group |
| Hard gate | Pass/fail check that overrides the numeric score |
| Critique loop | Synthesis ⇄ Critique cycle capped at `MAX_REVISIONS` |
| Best-effort | Highest-scoring draft returned when the cap/budget is hit |
| LLM-as-judge | LLM evaluating outputs against criteria |
| Trace | Persisted record of an agent step |
