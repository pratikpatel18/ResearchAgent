# 🧠 Multi-Agent Research & Report Generation System

[![ci](https://github.com/pratikpatel18/ResearchAgent/actions/workflows/ci.yml/badge.svg)](https://github.com/pratikpatel18/ResearchAgent/actions/workflows/ci.yml)

> An autonomous pipeline that takes a research question, gathers sources, **cross-verifies every claim**, writes a **fully cited report**, critiques its own draft and revises it, with no human writing the intermediate work.

**Author:** Pratik Patel (`pratikpatel18`) · **Type:** Final-year B.Tech project / AI-ML engineering portfolio · **Status:** Documentation v1.1 (changes in `docs/CHANGELOG.md`) · **License:** MIT

---

> **Build status:** Phases 0–14 built: agents, API, knowledge base, Streamlit dashboard and Docker Compose. Phase 15 (quality and coverage) in progress. Benchmark numbers come with Phase 17. See [`docs/TODO.md`](docs/TODO.md).

## 1. The problem in one minute

Analysts spend hours on the same loop: ask a question → search several sources → cross-check facts → write a report → get it reviewed. A single LLM call can write a fluent report, but it **hallucinates, cannot show where a fact came from, and cannot tell old from new**. Nobody can act on it.

> The real problem is not "can an LLM write a report?" It is **"can I trust what it wrote?"**

This project closes that **trust gap**.

## 2. The solution: a research team made of agents

| Human role | Agent | One job |
|---|---|---|
| Researcher | **Retrieval Agent** | Split the question into sub-queries; gather web + internal-document sources |
| Fact-checker | **Verification Agent** | Extract atomic claims; check each across ≥ 2 *independent* sources; flag conflicts |
| Writer | **Synthesis Agent** | Write a schema-valid report where every statement cites a source chunk |
| Editor | **Critique Agent** | Run deterministic checks + rubric scoring; send the draft back (max 3 loops) or release it |

```
Query ─▶ Retrieval ─▶ Verification ─▶ Synthesis ─▶ Critique ──pass──▶ Final report + citation map + trace
                                          ▲            │
                                          └───fail─────┘   (max 3 loops, then best-effort)
```

## 3. What makes it trustworthy

- **RAG grounding:** the writer only sees verified *claims*, never the model's own memory.
- **Claim statuses:** `verified` (≥ 2 independent sources) · `low_confidence` (1 source, hedged) · `conflicting` (both values shown, never silently resolved) · `unsupported` (dropped).
- **Hard gates:** no uncited facts · all citation IDs real · all conflicts shown · schema valid · no unsupported claim · every citation drawn from its claim's own evidence · every confidence label matches the claim's status. A pretty report that fails a gate still fails.
- **Deterministic citation checker:** plain code, not an LLM, so a flattering judge can't approve a fake citation.
- **Full audit trail:** every sentence → claim → chunk → source URL; every agent step is stored.
- **Bounded autonomy:** caps on loops, time, cost and sub-queries.

## 4. Tech stack

| Layer | Technology |
|---|---|
| Orchestration | **LangGraph** (StateGraph with a conditional edge) |
| LLM | **Groq** (`openai/gpt-oss-120b` main, `openai/gpt-oss-20b` fast), free-tier throttle built in |
| Embeddings / vector store | `sentence-transformers` MiniLM (384-d) + **FAISS** `IndexFlatIP` |
| Web search | **Tavily** (primary) · SerpAPI (fallback) |
| Backend | **FastAPI** + Uvicorn, SSE streaming |
| Database | **PostgreSQL 16** (JSONB for flexible payloads) |
| Schemas | **Pydantic v2** |
| Dashboard | **Streamlit** |
| Packaging / CI | **Docker Compose** · **GitHub Actions** (offline: no LLM or search calls; tests use a recorded real run) |
| Quality | pytest, respx, ruff, mypy, pip-audit |

Dev environment: Windows 11 · VS Code · PowerShell · Docker Desktop (WSL2).

## What data leaves your machine

| Sent to | What | When |
|---|---|---|
| **Groq** (LLM) | Your question; passages from web pages **and from your uploaded internal documents**; the claims and report drafts built from them | Every run |
| **Tavily** (search; SerpAPI only if configured) | The search sub-queries written from your question | Every run that uses web search |
| **Hugging Face** | Nothing about you: the embedding model is downloaded when the image is built; the container runs offline (`HF_HUB_OFFLINE=1`). A local, non-Docker start may still check the Hub for the model | Image build |

Everything else stays local: runs, reports, traces, uploaded files and their vectors live in your PostgreSQL and FAISS.
Do not upload documents you may not share with these providers, or turn off **Use internal documents** for a run.
API keys never leave the machine except to their own provider, and logs redact them. Retention and the threat model:
[`docs/SECURITYCHECK.md`](docs/SECURITYCHECK.md).

## 5. Quick start (Windows / PowerShell)

```powershell
git clone https://github.com/pratikpatel18/ResearchAgent.git
cd ResearchAgent
copy .env.example .env        # fill GROQ_API_KEY, TAVILY_API_KEY, POSTGRES_PASSWORD, API_KEY
docker compose up -d --build
# API docs  → http://localhost:8000/docs
# Dashboard → http://localhost:8501
```

Start a run and fetch the report:

```powershell
$h = @{ "X-API-Key" = $env:API_KEY; "Content-Type" = "application/json" }
$b = @{ query = "Compare pricing strategies of top 3 SaaS analytics competitors" } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post -Uri http://localhost:8000/research -Headers $h -Body $b
do { Start-Sleep 5; $r = Invoke-RestMethod "http://localhost:8000/research/$($run.run_id)" -Headers $h; $r.status } while ($r.status -in "queued","running")
$r.report.executive_summary.statements | ForEach-Object { $_.text }
```

One-off CLI run (no API/UI): `python -m scripts.run_once "your question"`.

## 6. Documentation map

| Need | Open |
|---|---|
| Goals, requirements, risks, Definition of Done | [`docs/PROJECT_SPECS.md`](docs/PROJECT_SPECS.md) |
| How the system is built (graph, state, flow, trade-offs) | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| Agent logic, algorithms, prompts, Pydantic schemas | [`docs/AGENTS.md`](docs/AGENTS.md) |
| Repository layout, module responsibilities, build order | [`docs/STRUCTURE.md`](docs/STRUCTURE.md) |
| Tables, full SQL, FAISS mapping, metric views | [`docs/DATABASE.md`](docs/DATABASE.md) |
| Every endpoint, SSE events, error model | [`docs/API.md`](docs/API.md) |
| Feature catalogue with acceptance criteria | [`docs/FEATURES.md`](docs/FEATURES.md) |
| Run, configure, deploy, back up, troubleshoot | [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) |
| Threat model and security checklist | [`docs/SECURITYCHECK.md`](docs/SECURITYCHECK.md) |
| Test strategy, fixtures, CI | [`docs/TESTING.md`](docs/TESTING.md) |
| Benchmark, spot-check protocol, resume numbers | [`docs/EVALUATION.md`](docs/EVALUATION.md) |
| Phase-by-phase checklist and gates | [`docs/TODO.md`](docs/TODO.md) |
| One query traced through every stage (golden example) | [`docs/WALKTHROUGH.md`](docs/WALKTHROUGH.md) |
| Prompt drafts for every LLM call | [`docs/PROMPTS.md`](docs/PROMPTS.md) |
| Report section templates per `report_type` | [`docs/REPORT_TEMPLATES.md`](docs/REPORT_TEMPLATES.md) |
| Why each design choice was made | [`docs/DECISIONS.md`](docs/DECISIONS.md) |
| What changed between doc versions | [`docs/CHANGELOG.md`](docs/CHANGELOG.md) |
| Optional add-ons (n8n scheduler, trained verifier) | [`docs/EXTENSIONS.md`](docs/EXTENSIONS.md) |
| Pitch, resume bullet, interview Q&A, demo script | [`docs/INTERVIEW_GUIDE.md`](docs/INTERVIEW_GUIDE.md) |

**Suggested reading order:** README → PROJECT_SPECS → ARCHITECTURE → AGENTS → WALKTHROUGH → STRUCTURE → TODO. Open the others when you reach that step.

## 7. Build path (20 phases incl. 2.5, ~11 weeks)

Every agent has its own phase and must pass its tests before the next starts. Full checklists and gates: [`docs/TODO.md`](docs/TODO.md).

| Phases | Focus | Gate |
|---|---|---|
| 0–2 | Setup · config, schemas, DB · LLM client and tools | Tools work standalone; unit tests green |
| 2.5 | Spec sync (docs v1.1 into code) | Schemas, DB and config match the docs; golden fixtures validate |
| 3 | BaseAgent + **Retrieval Agent** | Retrieval tests green; live query read |
| 4 | **Verification Agent** (pure functions → extraction → judging → conflicts) | 15 % vs 10 % conflict test passes |
| 5 | **Synthesis Agent** | Every statement cited; revision mode works |
| 6 | **Critique Agent** | Hard gates cannot be overridden by the LLM score |
| 7 | Agent integration and hardening | Manual 4-agent chain gives a cited report; agent coverage ≥ 85 % |
| 8–9 | LangGraph loop · run service and first live run | Fail-then-pass and cap tests green; CLI run works |
| 10–11 | API core · SSE, evidence, export, health | Every endpoint behaves as in `docs/API.md` |
| 12–13 | Knowledge base and demo seed · Streamlit dashboard | 3-minute demo runs from the UI |
| 14–16 | Docker Compose · CI and coverage · security hardening | Clean-machine start; CI green; checklist ticked |
| 17–18 | Benchmark and evaluation · polish and portfolio | Real numbers in README; Definition of Done met |

**Never cut:** claim verification, citation checking, the loop cap, the benchmark. **Cut first if behind:** SSE (use polling), DOCX export, upload UI, extra report types, caching.

## 8. Results (fill after the benchmark, never before)

| Metric | Result | Source |
|---|---|---|
| Time per report (pipeline vs manual) | _pending_ | `benchmarks/results.md` |
| Independent sources cited per report | _pending_ | `v_summary_metrics` |
| First-pass critique rate | _pending_ | `critiques` |
| Spot-checked claims correctly grounded | _pending_ | `claim_labels` |
| Mean quality-score lift (draft 1 → final) | _pending_ | `critiques` |
| Mean cost per report | _pending_ | `llm_calls` |

Only numbers produced by the benchmark harness may appear on a resume. See [`docs/EVALUATION.md`](docs/EVALUATION.md).

## 9. Limitations (state these first)

1. The Verification Agent is an **LLM-as-judge**, not a certified fact-checker. It reduces hallucination risk, it does not eliminate it.
2. Verification measures **agreement among retrieved sources**, not truth. If every source is wrong, a claim can still be `verified`.
3. **Search quality bounds the whole system.**
4. "Independent" is a heuristic (domain, duplicate content, publisher group).
5. The critique loop adds **latency and cost** (that is why it is capped).
6. MVP runs execute in-process; a restart marks running runs `INTERRUPTED`.
7. Text only: no scanned PDFs, images or charts. English only.

Production path: benchmark the judge against labelled data, add a fact-check API and primary-source connectors, caching, cost monitoring, queue workers, real auth. See `docs/ARCHITECTURE.md` §14.

## 10. Common commands

| Task | Command |
|---|---|
| Start everything | `docker compose up -d --build` |
| Logs | `docker compose logs -f api` |
| Tests | `pytest -q` |
| Lint / types | `ruff check .` · `mypy agents graph tools schemas services` |
| Seed demo data | `python -m scripts.seed_demo_data` |
| Run benchmark | `python -m benchmarks.run_benchmark` |
| Stop (keep data) | `docker compose down` |
| Wipe everything | `docker compose down -v` |
