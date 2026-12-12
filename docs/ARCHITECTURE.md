# ARCHITECTURE.md: How the system is built

> v1.1 · Scope and goals: [PROJECT_SPECS.md](PROJECT_SPECS.md) · Agent internals: [AGENTS.md](AGENTS.md) · Data: [DATABASE.md](DATABASE.md)

## 1. Principles

| # | Principle | Consequence |
|---|---|---|
| P1 | One agent, one job | Narrow prompts and tools; independently testable |
| P2 | Nothing enters the report without a source | Citation IDs mandatory; hard gates enforce it |
| P3 | Disagreement is data | Conflicts are shown, never silently resolved |
| P4 | Bounded autonomy | Caps on loops, time, cost, sub-queries |
| P5 | Deterministic checks beat LLM judgement where possible | Citation checker, schema validation, URL safety are plain code |
| P6 | Everything is traceable | Every step persisted; every claim → chunk → URL |
| P7 | Swappable providers | LLM, search and embeddings sit behind thin interfaces |
| P8 | Simple infra | Embedded FAISS, one Postgres, in-process async for the MVP |

## 2. System context

```
 Analyst / Sales rep / Integrator ──▶ Streamlit UI or REST API ──▶ Research System
                                                                    │   │   │
                                              LLM API (Anthropic) ◀─┘   │   └─▶ Internal docs (FAISS)
                                              Search API (Tavily/SerpAPI) ◀┘
```
External dependencies: LLM API and Search API. Everything else is self-hosted in Docker.

## 3. Containers (Docker Compose network `research_net`)

```
 dashboard (Streamlit :8501) ──HTTP/SSE──▶ api (FastAPI :8000)
                                            ├─ routers, services, LangGraph workflow
                                            ├─ embedded FAISS + sentence-transformers
                                            └──SQL──▶ postgres :5432   (volume pg_data)
                                  FAISS file ──────▶ volume faiss_data;  model cache ▶ hf_cache
```
FAISS is an **in-process library** inside `api`, not a separate server. Postgres is **not** published to the host by default.

## 4. Layers and responsibilities

| Layer | Contents | Must NOT |
|---|---|---|
| API | Routers, auth, rate limit, validation | Contain business logic |
| Services | `run_service`, `trace_service`, `export_service`, `llm_client`, `embed_service`, `events` | Know about agent prompts |
| Orchestration | `graph/workflow.py`, `graph/state.py` | Call the LLM directly |
| Agents | Retrieval, Verification, Synthesis, Critique (extend `BaseAgent`) | Call each other (the graph does) |
| Tools | `web_search`, `faiss_retriever`, `citation_checker`, `chunker`, `url_safety` | Hold state across runs |
| Persistence | PostgreSQL + FAISS file | n/a |

Dependency direction is one-way: **api → services → graph → agents → tools → schemas/db**.

## 5. Agent graph (LangGraph)

```
START ▶ retrieval ▶ verification ▶ synthesis ▶ critique ─┬─ pass / cap / budget / cancel ▶ finalize ▶ END
                                       ▲                  │
                                       └──── fail ◀───────┘   (feedback list passed back)
```
Nodes: `retrieval`, `verification`, `synthesis`, `critique`, `finalize`. One conditional edge after `critique`.

```python
def route_after_critique(state) -> str:
    if state.get("cancelled") or state.get("budget_exceeded"): return "finalize"
    if state["passed"]:                                         return "finalize"
    if state["iteration"] >= state["max_iterations"]:           return "finalize"   # best-effort
    s = [c["overall_score"] for c in state["critiques"]]
    if len(s) >= 2 and s[-1] < s[-2] + state["min_score_gain"]: return "finalize"   # no-progress guard
    return "synthesis"
```

**State (`ResearchState`)**: inputs (`run_id, query, report_type, options`) · retrieval (`sub_queries, chunks`) · verification (`claims`) · loop (`iteration, max_iterations, drafts, critiques, feedback`) · control (`cancelled, budget_exceeded, warnings`) · final (`final_report, final_revision, passed, outcome`) · `step_counter`. Each agent returns **only the keys it owns**; LangGraph merges them. Growing lists (`drafts`, `critiques`, `warnings`) are declared with an append reducer (`Annotated[list, operator.add]`) and agents return only the **new** items; every other key is overwritten. `min_score_gain` is copied into state from config at run start.

**Finalize** picks the best revision: prefer revisions with all gates passing, then highest overall score. `outcome = passed` if that revision passed, else `best_effort`. If no revision exists (budget, timeout or cancel before the first draft), the run ends `failed` (or `cancelled`) with the matching `error_code` and no `reports` row.

## 6. Request flow

1. `POST /research` validates input, inserts a `queued` run, returns **202** + `run_id` + links.
2. `run_service` starts the graph as a background `asyncio` task (status → `running`).
3. Retrieval → Verification → Synthesis → Critique; each step writes an `agent_traces` row and emits SSE events.
4. On fail, Synthesis revises using structured feedback; on pass/cap, Finalize writes `reports`, run totals and the citation map.
5. Client polls `GET /research/{id}`, streams `/stream`, or replays `/trace`.

## 7. Run lifecycle and concurrency

```
queued ▶ running ▶ completed (passed | best_effort)
                ├▶ failed (error_code)
                └▶ cancelled
```

| Concern | Design |
|---|---|
| Execution (MVP) | `asyncio.create_task` in the API process; state in Postgres; **one** Uvicorn worker |
| CPU-bound work | Embedding, FAISS search and chunking via `asyncio.to_thread`, so SSE heartbeats and `/health` never stall |
| DB access | SQLAlchemy 2 async + asyncpg; short sessions per agent step |
| FAISS writes | One `asyncio.Lock`; save to a temp file, then `os.replace` (atomic) |
| Queueing | Up to `MAX_CONCURRENT_RUNS` running and `MAX_QUEUED_RUNS` waiting (`queued`); beyond that `429 TOO_MANY_RUNS` |
| Execution (V2) | Celery/RQ + Redis workers; API only enqueues |
| Restart | Runs left `queued/running` become `failed / INTERRUPTED` at startup |
| Inside a run | Sub-queries via `asyncio.gather` (semaphore 4); claim LLM calls semaphore 4; agents themselves are sequential |
| Cancel | `cancel_requested` flag in DB; checked at each node entry |
| Global guards | `RUN_TIMEOUT_SECONDS`, `RUN_MAX_COST_USD`, `MAX_SUBQUERIES`, `MAX_CONCURRENT_RUNS`, per-key rate limit |
| Events | In-process `EventBus`; every event is also written to `run_events` with a per-run `seq` (the SSE `id`), so replay and `Last-Event-ID` survive a restart |

## 8. Retrieval and indexing

| Scope | Content | Lifetime | Storage |
|---|---|---|---|
| **Internal (persistent)** | Uploaded company docs, prior reports | Until deleted | FAISS file + `documents` / `source_chunks` rows |
| **Run-scoped (ephemeral)** | Web chunks for one run | One run | In-memory ranking; chunk text saved in Postgres for citations |

Web content is time-sensitive, so it never pollutes the persistent index. **Chunk IDs** are `S{source}-C{chunk}`, stable within a run, e.g. `[S3-C2]`.

| Parameter | Default |
|---|---|
| Web results per sub-query | 8 |
| Internal k per sub-query | 5 (similarity floor 0.30) |
| Chunks kept per sub-query | 8 (README range 5–10) |
| Diversity rule | ≥ 2 distinct domains when available |
| Recency boost | Chunks dated within 12 months for `competitor_brief` and `regulatory_summary`; undated chunks are neither boosted nor penalised |
| Chunk size | 250 tokens, 40 overlap, counted with the embedding tokenizer (fits MiniLM's 256 word-piece limit) |
| Web content | Tavily `raw_content` when present, else `content`; SerpAPI fallback is snippet-only (warning `snippet_only_sources`); no direct page fetching in the MVP |
| Internal chunks in a run | Copied as run-scoped `source_chunks` rows (own `S#-C#`, `origin_chunk_id` → persistent chunk), so every citation has an ID and history survives document deletion |

## 9. Error handling

| Failure | Response |
|---|---|
| LLM 429/5xx/timeout | Retry ×3 with backoff + jitter, then fail the node |
| Invalid JSON/schema | One repair call with the validation error; second failure fails the node |
| Search provider down | Fallback provider → FAISS-only → fail only if zero chunks (`NO_SOURCES_FOUND`) |
| Budget exceeded | Stop LLM calls; finalise best draft with `best_effort` + warning (`BUDGET_EXCEEDED`); if no draft exists yet → `failed/BUDGET_EXCEEDED` |
| Timeout | Cancel graph; finalise what exists or `failed/TIMEOUT` |
| No claim survives | `INSUFFICIENT_EVIDENCE` |
| Unsafe URL | Skip and log |
| DB failure | Short retry; then fail the run |

Principle: **fail loudly, degrade gracefully.** Partial results are always labelled.

## 10. Observability

`agent_traces` (timing, tokens, summaries, tool calls) · `llm_calls` ledger (model, tokens, latency, cost) · JSON logs with `run_id` · `/metrics/summary` · Streamlit timeline. Traces store **summaries**, not full prompts, unless `TRACE_FULL_PROMPTS=true`.

## 11. Design decisions and trade-offs

| Decision | Alternative | Why | Gives up |
|---|---|---|---|
| Separate agents | One mega-prompt | Testable roles, isolated failures | More calls and latency |
| LangGraph | Hand-rolled loop | Typed state, conditional edges, visualisable | Framework dependency |
| RAG grounding | Pure generation | Prevents hallucination; enables citations | Quality bounded by retrieval |
| FAISS (embedded) | pgvector, Pinecone | Zero ops | No metadata filtering |
| Exact `IndexFlatIP` | IVF/HNSW | Small corpus | Won't scale to millions |
| Ephemeral web index | Persist everything | Avoid stale bleed | Re-embedding per run |
| LLM-as-judge | Trained NLI | Fast to build | Shared blind spots (mitigated) |
| Deterministic citation checker | LLM only | Independent trust anchor | May miss paraphrase mismatches |
| Pydantic output | Free text | Parseable, validated | Repair retries |
| Cap = 3 | Unlimited | Bounded cost | May return best-effort |
| Show conflicts | Pick majority | Honest | Longer reports |
| In-process async | Celery now | Simple Compose | Runs lost on restart |
| Streamlit | React | Hours not days | Less customisable |
| Postgres + JSONB | NoSQL | Relational integrity | Migrations |

## 12. Cross-cutting rules

- **Prompts** live in `prompts/*.md` with a version header; the version is stored on trace rows.
- **Untrusted data:** retrieved text is wrapped in `<untrusted_source id=…>` tags and treated as data only.
- **Synthesis sees the claim table, not raw chunks**, so ungrounded content cannot re-enter.
- **Config** is read once by `config.py`; **cost** is accumulated in `llm_client`.
- **CPU-bound work** (embeddings, FAISS, chunking) never runs directly on the event loop.
- **Claim refs** are `K#`; chunk refs are `S#-C#`.

## 13. Security (summary)

Untrusted-data delimiters, no side-effecting agent tools, SSRF guard, hashed API keys, rate limits, run caps, secret redaction. Full checklist: [SECURITYCHECK.md](SECURITYCHECK.md).

## 14. Scaling and production path

| Concern | Today | Production |
|---|---|---|
| Execution | In-process async | Celery/Arq workers + Redis |
| Vector store | Embedded FAISS | pgvector or managed vector DB |
| Search cache | None | Redis keyed by normalised sub-query + date |
| Judge reliability | Prompted LLM | Benchmark vs labels; trained verifier; cross-model judging |
| Fact-checking | LLM verification | External fact-check APIs, primary-source connectors (filings, regulators) |
| Auth | Static key seeded to hashed table | OAuth/SSO, per-tenant quotas |
| Observability | Postgres + logs | OpenTelemetry, Langfuse/LangSmith, Grafana |
| Cost control | Per-run cap | Per-tenant budgets, model routing |
| Human oversight | None | Approval queue; reviewer edits become eval data |
| Data | Local volumes | Managed Postgres, S3 for exports and index snapshots |
