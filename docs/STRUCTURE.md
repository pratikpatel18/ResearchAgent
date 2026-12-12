# STRUCTURE.md: Repository layout and conventions

> v1.1 · Where every file lives, what it does, and the order to build it.

## 1. Repository tree

```
multi-agent-research/
├── agents/                      # one class per agent; each ≲ 300 LOC
│   ├── base.py                  # BaseAgent: tracing, cancel check, events, cost accounting
│   ├── retrieval_agent.py
│   ├── verification_agent.py    # + pure functions: decide_status, confidence, numbers_agree
│   ├── synthesis_agent.py
│   └── critique_agent.py        # + hard_gates()
├── graph/
│   ├── state.py                 # ResearchState (TypedDict)
│   └── workflow.py              # build_graph, route_after_critique, finalize_node
├── tools/
│   ├── web_search.py            # Tavily + SerpAPI fallback
│   ├── faiss_retriever.py       # persistent internal index + in-memory ranking helper
│   ├── citation_checker.py      # deterministic trust anchor
│   ├── chunker.py
│   └── url_safety.py            # SSRF guard, registrable_domain, publisher_group, content_hash
├── schemas/
│   ├── report_schema.py         # Report, CitedStatement, ConflictNote, CritiqueResult…
│   ├── claim_schema.py          # Claim, Evidence
│   ├── llm_schema.py            # DecomposeOutput, ExtractionOutput, JudgeOutput, RubricOutput
│   └── api_schema.py            # request/response/error models
├── prompts/                     # versioned Markdown prompts
│   ├── retrieval.md  verification.md  synthesis.md  critique.md
├── services/
│   ├── llm_client.py            # provider abstraction, retries, JSON repair, cost
│   ├── embed_service.py         # singleton embedding model
│   ├── run_service.py           # create / execute / cancel / finish runs
│   ├── trace_service.py         # repository functions (runs, traces, sources, claims, …)
│   ├── export_service.py        # JSON / Markdown / DOCX
│   ├── events.py                # in-process EventBus (replay + SSE)
│   └── logging_setup.py         # JSON logs, run_id contextvar, secret redaction
├── api/
│   ├── main.py                  # app factory, lifespan, CORS, error handlers, request-ID
│   ├── deps.py                  # auth, rate limit, idempotency, DB session
│   └── routers/                 # research.py documents.py benchmarks.py health.py
├── dashboard/
│   ├── app.py                   # Streamlit entry (Research · History · Documents · Metrics)
│   └── components/              # trace_view.py report_view.py conflicts_view.py
├── db/
│   ├── schema.sql               # full DDL (see DATABASE.md)
│   ├── migrations/              # Alembic (V1+)
│   └── session.py
├── benchmarks/
│   ├── queries.yaml             # 15–20 queries
│   ├── run_benchmark.py
│   └── report_template.md       # → results.md
├── scripts/
│   ├── run_once.py              # CLI single run
│   ├── ingest_documents.py
│   └── seed_demo_data.py        # conflict pair + fail→pass revision, zero API spend
├── config/
│   ├── publisher_groups.yaml    # syndication/parent groups (e.g. prnewswire.com: wire)
│   ├── reliability.yaml         # domain lists → reliability prior (AGENTS.md §4)
│   └── templates.yaml           # report section templates (REPORT_TEMPLATES.md)
├── tests/
│   ├── unit/  integration/  fixtures/  fakes.py
│   └── fixtures/golden/         # every stage of WALKTHROUGH.md as JSON
├── docs/                        # all project documentation (incl. WALKTHROUGH, PROMPTS, REPORT_TEMPLATES, DECISIONS, CHANGELOG)
├── docker/                      # api.Dockerfile  dashboard.Dockerfile
├── .github/workflows/ci.yml
├── config.py                    # Pydantic BaseSettings, single source of config
├── docker-compose.yml           # full stack (Phase 14)
├── docker-compose.dev.yml       # database only, for local development (Phase 1+)
├── .env.example  .gitignore  .gitattributes  .dockerignore
├── pyproject.toml
└── README.md
```

## 2. Dependency rules

```
api ─▶ services ─▶ graph ─▶ agents ─▶ tools ─▶ schemas / db
```
- No upward imports (tools never import agents; agents never import api).
- Agents never call other agents; the graph does.
- Only `llm_client` talks to the Anthropic SDK; only `web_search` talks to Tavily/SerpAPI; only `db/session.py` opens connections.
- Pure logic (status decision, gates, routing, citation checks) stays in plain functions so it can be unit-tested without mocks.
- CPU-bound calls (embeddings, FAISS, chunking) go through `asyncio.to_thread`.

## 3. Conventions

| Topic | Rule |
|---|---|
| Typing | Type hints everywhere; `mypy` clean |
| Style | `ruff`; `pathlib` for paths (no hard-coded `\`) |
| IDs | UUID v4 for exposed entities; `S#-C#` chunk refs; `K#` claim refs |
| Time | UTC ISO-8601 |
| JSON fields | `snake_case` |
| SQL | Parameterised only; no string-built queries |
| Prompts | Versioned; version saved on trace rows |
| Config | Only via `config.py`; no `os.environ` scattered in code |
| Commits | Small, e.g. `feat(verification): flag conflicting claims` |
| Line endings | LF for scripts and Dockerfiles (`.gitattributes`) |

## 4. State ownership

| Agent | Owns (writes) |
|---|---|
| Retrieval | `sub_queries`, `chunks`, `warnings` |
| Verification | `claims` |
| Synthesis | `drafts`, `iteration` |
| Critique | `critiques`, `feedback`, `passed` |
| Finalize | `final_report`, `final_revision`, `outcome` |

Growing lists (`drafts`, `critiques`, `warnings`) use an append reducer; agents return only the new items.

## 5. Build order (each step depends only on earlier ones)

1. `config.py`, `logging_setup.py` → 2. `schemas/` → 3. `db/` + `trace_service.py` → 4. `llm_client.py` + `FakeLLM` → 5. `tools/` (chunker, url_safety, embed, FAISS, web_search, citation_checker) → 6. `agents/` (base → retrieval → verification → synthesis → critique) → 7. `graph/` → 8. `run_service.py` + `scripts/run_once.py` → 9. `api/` → 10. `dashboard/` → 11. Docker Compose → 12. tests/CI gaps → 13. benchmark.

Add repository functions (`insert_sources`, `insert_claims`, `insert_revision`, …) **as each agent needs them**, not up front. Detailed checklist: [TODO.md](TODO.md).

## 6. Where to find what

| Question | File |
|---|---|
| Which env var controls X? | `docs/PROJECT_SPECS.md` §8 |
| Where is the loop decision? | `graph/workflow.py` → `route_after_critique` |
| Where is a claim's status decided? | `agents/verification_agent.py` → `decide_status` |
| Where are hard gates? | `agents/critique_agent.py` → `hard_gates` |
| Where do citations get checked? | `tools/citation_checker.py` |
| Where is cost tracked? | `services/llm_client.py` → `llm_calls` |
| What does each stage output for a real query? | `docs/WALKTHROUGH.md` |
| Why was X decided? | `docs/DECISIONS.md` |
