# API.md: REST API reference

> v1.1 · FastAPI · Base URL `http://localhost:8000` · Swagger `/docs` · ReDoc `/redoc` · OpenAPI `/openapi.json`

## 1. Conventions

| Item | Rule |
|---|---|
| Style | REST over HTTP/JSON; SSE for live progress; uploads use `multipart/form-data` |
| IDs / time / naming | UUID v4 · ISO-8601 UTC · `snake_case` |
| Pagination | `limit` (default 20, max 100) + `offset`; responses include `total` |
| Long work | `POST /research` returns **202** immediately; poll, stream or replay. Optional `?wait=true` blocks ≤ 15 s |
| Idempotency | Optional `Idempotency-Key` header; same key + same body within 24 h returns the original run; same key + **different** body → `409 IDEMPOTENCY_CONFLICT` |
| Versioning | Root paths = v1. Breaking changes move to `/v2`. Clients must ignore unknown fields and unknown SSE events |

## 2. Authentication and rate limits

- Header `X-API-Key: <key>` on every endpoint except `GET /health`. Compared in constant time against SHA-256 hashes in `api_keys`; the `API_KEY` env var seeds the first key.
- Missing/invalid → `401 UNAUTHORIZED`; revoked → `401 KEY_REVOKED`.
- Browser `EventSource` cannot set headers, so SSE accepts `?api_key=` **only** when `ALLOW_QUERY_API_KEY=true` (default off).

| Scope | Default | Exceeded |
|---|---|---|
| Per key, POST endpoints | `RATE_LIMIT_PER_MINUTE` = 10 | `429 RATE_LIMITED` + `Retry-After` |
| Concurrent runs | `MAX_CONCURRENT_RUNS` = 2 running + `MAX_QUEUED_RUNS` = 5 queued | `429 TOO_MANY_RUNS` when the queue is full |

Rate-limit counters are an in-memory sliding window per key (valid because the API runs a single worker; move to Redis with V2 workers). Every response carries `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`, and `X-Request-ID`.

## 3. Error model

```json
{"error": {"code": "VALIDATION_ERROR", "message": "query must be between 5 and 2000 characters",
           "details": [{"field": "query", "issue": "too_short"}], "request_id": "req_8f3c2a1b"}}
```

| HTTP | `code` | When |
|---|---|---|
| 400 | `BAD_REQUEST` | Malformed JSON, unsupported export format |
| 401 | `UNAUTHORIZED` / `KEY_REVOKED` | Key problems |
| 404 | `NOT_FOUND` | Unknown run/document/benchmark |
| 409 | `RUN_NOT_FINISHED` · `RUN_ALREADY_FINISHED` · `RUN_IN_PROGRESS` · `DUPLICATE_DOCUMENT` · `IDEMPOTENCY_CONFLICT` | State conflicts |
| 413 | `PAYLOAD_TOO_LARGE` | Upload > `MAX_UPLOAD_MB` |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Not `.txt .md .pdf .docx` |
| 422 | `VALIDATION_ERROR` | Pydantic failure |
| 429 | `RATE_LIMITED` · `TOO_MANY_RUNS` | Throttled |
| 500 / 502 / 503 | `INTERNAL_ERROR` · `UPSTREAM_ERROR` · `NOT_READY` | Server / provider / readiness |

**Run-level error codes** (stored in `research_runs.error_code`, not HTTP errors): `NO_SOURCES_FOUND` · `INSUFFICIENT_EVIDENCE` · `LLM_FAILURE` · `SCHEMA_VALIDATION_FAILED` · `BUDGET_EXCEEDED` · `TIMEOUT` · `INTERRUPTED` · `CANCELLED`.

## 4. Endpoint summary

| Method | Path | Purpose |
|---|---|---|
| **POST** | `/research` | ⭐ Start a run |
| GET | `/research` | List runs (filter, sort, paginate) |
| GET | `/research/{run_id}` | Status, progress, and the final report when complete |
| GET | `/research/{run_id}/report` | Export `json` / `md` / `docx` |
| GET | `/research/{run_id}/trace` | Ordered agent steps (`?since_step=N`) |
| GET | `/research/{run_id}/stream` | SSE live events |
| GET | `/research/{run_id}/sources` | Sources (+ chunks) |
| GET | `/research/{run_id}/claims` | Claims with status and evidence |
| POST | `/research/{run_id}/claims/{claim_ref}/label` | Record manual spot-check label |
| GET | `/research/{run_id}/citations` | Citation map for the final report |
| GET | `/research/{run_id}/revisions` | All drafts + critiques |
| POST | `/research/{run_id}/cancel` | Request cancellation |
| DELETE | `/research/{run_id}` | Delete run and children |
| POST / GET | `/documents` | Ingest / list internal documents |
| GET / DELETE | `/documents/{document_id}` | Details / remove + reindex |
| POST | `/documents/reindex` | Rebuild FAISS from stored chunks |
| POST / GET | `/benchmarks` | Start / list benchmarks |
| GET | `/benchmarks/{benchmark_id}` | Status + summary metrics |
| PATCH | `/benchmarks/{benchmark_id}/items/{item_id}` | Record manual baseline minutes / notes |
| GET | `/metrics/summary` | Aggregate performance metrics |
| GET | `/health` | Liveness/readiness (no auth) |

## 5. Research endpoints

### 5.1 `POST /research` (start a run)

| Field | Type | Default | Constraint |
|---|---|---|---|
| `query` | string | required | 5–2000 chars |
| `report_type` | enum | `competitor_brief` | `competitor_brief` · `sales_call_prep` · `regulatory_summary` |
| `options.max_iterations` | int | 3 | 1–5 |
| `options.pass_threshold` | float | 0.80 | 0.5–0.95 |
| `options.max_subqueries` | int | 5 | 1–8 |
| `options.use_internal_kb` / `use_web_search` | bool | true | n/a |
| `options.min_independent_sources` | int | 2 | 1–4 |
| `options.max_cost_usd` | float | 1.00 | capped at `RUN_MAX_COST_USD` |
| `options.include_domains` / `exclude_domains` | string[] | `[]` | web-search filters |
| `metadata` | object | `{}` | free-form client tags |

```json
{"query": "Compare pricing strategies of top 3 SaaS analytics competitors",
 "report_type": "competitor_brief", "options": {"max_iterations": 3, "pass_threshold": 0.8},
 "metadata": {"requested_by": "priya@example.com"}}
```

**202 response**
```json
{"run_id": "3f2b6c1e-9d4a-4c7b-8a55-0b1d2e3f4a5b", "status": "queued",
 "query": "…", "report_type": "competitor_brief", "created_at": "2026-10-03T09:15:30Z",
 "links": {"self": "/research/3f2b…", "stream": "/research/3f2b…/stream",
           "trace": "/research/3f2b…/trace", "report": "/research/3f2b…/report"}}
```
Errors: 401, 422, 429.

### 5.2 `GET /research` (list)
Filters: `status`, `outcome`, `report_type`, `q` (substring), `created_after`, `created_before`; `sort` = `created_at` (default `-created_at`) · `duration_ms` · `final_score` (prefix `-` for desc). Returns `{total, limit, offset, items:[{run_id, query, report_type, status, outcome, final_score, iterations_used, duration_ms, total_cost_usd, created_at, completed_at}]}`.

### 5.3 `GET /research/{run_id}` (run detail)
- **running:** `progress: {current_agent, iteration, steps_completed, sub_queries}`, `warnings`.
- **completed:** `outcome`, `iterations_used`, `final_score`, `passed_critique`, `metrics` (`duration_ms`, tokens, `total_cost_usd`, `search_calls`, `independent_sources_cited`, claim counts by status), `warnings`, and `report` (see §9).
- **failed:** `error: {code, message}`, `warnings`.

### 5.4 `GET /research/{run_id}/report`
`format` = `json` (default) · `md` · `docx`; `revision` (specific draft); `include_trace` (bool). Markdown has inline `[S3-C2]` citations, a Sources section and Confidence Notes. DOCX downloads as `research_<run_id>.docx` (python-docx). Errors: `409 RUN_NOT_FINISHED`, `404`, `400`.

### 5.5 `GET /research/{run_id}/trace`
`steps:[{step_index, agent, iteration, status, started_at, duration_ms, tokens_in, tokens_out, cost_usd, input_summary, output_summary, tool_calls}]`. `?since_step=N` returns only newer steps (efficient polling).

### 5.6 Evidence endpoints

| Endpoint | Params | Returns |
|---|---|---|
| `/sources` | `include_chunks`, `cited_only` | `source_ref, origin, title, url, domain, published_at, reliability_score, duplicate_of, cited_in_final, chunks[]` |
| `/claims` | `status`, `subject`, `include_evidence` | `summary` counts + claims with `claim_ref, text, subject, status, confidence, independent_source_count, conflict_group_id, rationale, evidence[{chunk_ref, stance, strength, extracted_value, excerpt, url}]` |
| `/citations` | n/a | One entry per cited statement: `section_key, statement_idx, statement, claim_refs[], claim_statuses[], chunks[{chunk_ref, source_title, url, excerpt, origin}]` |
| `/revisions` | `include_content` | Each draft with its critique (`overall_score`, per-dimension `scores`, `passed`, `hard_gate_failures`, `feedback[]`) and `selected_revision` |
| `POST /claims/{claim_ref}/label` | body `{grounded: bool, error_type?, notes?}` | Saves a spot-check label to `claim_labels` |

### 5.7 Cancel and delete
`POST /research/{run_id}/cancel` → **202** `{run_id, status, cancel_requested: true}`; agents stop at the next step boundary; final `status=cancelled`, partial artifacts kept. `409 RUN_ALREADY_FINISHED` if done. `DELETE /research/{run_id}` → **204** (cascades); a running run returns `409 RUN_IN_PROGRESS`.

## 6. Document (knowledge base) endpoints

`POST /documents` (multipart): `file` (`.txt .md .pdf` text-based `.docx`, ≤ `MAX_UPLOAD_MB`), optional `title`, `doc_type` (`competitor_brief|policy|report|other`), `source_uri`, `metadata` (JSON string). Pipeline: extract → chunk (250/40) → embed → add to FAISS → persist chunks → save index. **201** `{document_id, title, doc_type, num_chunks, ingested_at}`. Errors: 409 duplicate hash, 413, 415 (scanned PDFs rejected), 422.
`GET /documents` (`doc_type`, `q`, `limit`, `offset`) → `{items, total, limit, offset}` · `GET /documents/{id}` (metadata + `first_chunks`, up to 3) · `DELETE /documents/{id}` → **202** `{"status":"reindexed"}` · `POST /documents/reindex` → **202** `{"status":"reindexed", "vectors"}`. Both rebuild the index before answering (D-024); `GET /health` → `faiss.status` is `reindexing` while one runs.

## 7. Benchmarks and metrics

- `POST /benchmarks` `{name, description, queries?, config?, run_sequentially}`; if `queries` omitted, uses `benchmarks/queries.yaml`. **202** `{benchmark_id, items, status}`.
- `GET /benchmarks/{id}` returns `progress` and `summary` (`avg_pipeline_minutes`, `avg_manual_minutes`, `speedup_x`, `first_pass_rate_pct`, `avg_sources_cited`, `grounded_claims_pct`, `avg_cost_usd`, `avg_iterations`) plus items. Numbers in docs examples are **placeholders**, not results.
- `PATCH /benchmarks/{id}/items/{item_id}` `{manual_baseline_minutes, evaluator_notes}`; the summary is recalculated.
- `GET /metrics/summary` (`from`, `to`, `report_type`) → `{runs, avg_seconds_per_report, p50_seconds, avg_sources_per_report, first_pass_rate_pct, avg_iterations, avg_cost_usd, avg_score_lift, window}`.

## 8. Health and SSE

`GET /health` (no auth) → `{status, version, checks:{database, faiss{vectors, consistent_with_db}, embedding_model, llm_configured, search_configured}}`. Returns **503** `degraded` if DB or FAISS is not ready. It never calls external APIs.

`GET /research/{run_id}/stream` (`text/event-stream`): replays past events, then streams live; `: ping` every 15 s; closes after `run_finished`; supports `Last-Event-ID`. Each event's `id` is its per-run `seq` from `run_events`, so replay works after an API restart. The Streamlit dashboard uses **polling** (`/trace?since_step`) as its main path; SSE is for API clients.

| Event | Payload |
|---|---|
| `run_started` | `{run_id, query, config}` |
| `agent_started` | `{step_index, agent, iteration}` |
| `agent_progress` | `{step_index, agent, message, detail}` |
| `tool_call` | `{agent, tool, args_summary, ok, duration_ms}` |
| `agent_completed` | `{step_index, agent, iteration, duration_ms, output_summary}` |
| `critique_result` | `{iteration, overall_score, passed, hard_gate_failures, feedback_count}` |
| `revision_requested` | `{iteration, reason, feedback_items}` |
| `warning` | `{code, detail}` |
| `run_finished` | `{status, outcome, final_score, duration_ms, links}` |
| `error` | `{code, message}` |

Fallback if SSE is unavailable: poll `GET /research/{id}/trace?since_step=N` every 2 s.

## 9. Data models

**Report JSON:** `title, query, report_type, revision, generated_at, executive_summary{key,title,statements[],table}, sections[], confidence_notes{conflicts[{topic,positions[],note}], low_confidence[], limitations[]}, sources[]`. Each statement: `{text, citations[], claim_refs[], confidence_label}`; table cells are `{value, citations[]}`. Full Pydantic definitions: [AGENTS.md](AGENTS.md) §10.

**Request/response models (`schemas/api_schema.py`):**
```python
class ResearchOptions(BaseModel):
    max_iterations: int = Field(3, ge=1, le=5)
    pass_threshold: float = Field(0.80, ge=0.5, le=0.95)
    max_subqueries: int = Field(5, ge=1, le=8)
    use_internal_kb: bool = True
    use_web_search: bool = True
    min_independent_sources: int = Field(2, ge=1, le=4)
    max_cost_usd: float = Field(1.0, gt=0)
    include_domains: list[str] = []
    exclude_domains: list[str] = []

class ResearchRequest(BaseModel):
    query: str = Field(min_length=5, max_length=2000)
    report_type: Literal["competitor_brief","sales_call_prep","regulatory_summary"] = "competitor_brief"
    options: ResearchOptions = ResearchOptions()
    metadata: dict[str, Any] = {}
```

## 10. Status and outcome semantics

| `status` | `outcome` | Meaning | Report? |
|---|---|---|---|
| `queued` | n/a | Waiting for a slot | No |
| `running` | n/a | Agents executing | No (partial trace/claims viewable) |
| `completed` | `passed` | All gates + threshold met | ✅ |
| `completed` | `best_effort` | Cap/budget/no-progress guard hit; best revision returned | ✅ **needs human review** |
| `failed` | `failed` | Unrecoverable; see `error.code` | No (unless partial) |
| `cancelled` | `cancelled` | User/timeout cancel | No (partial kept) |

## 11. Usage examples

**PowerShell** (use `Invoke-RestMethod`; inline JSON with `curl` mangles quotes):
```powershell
$h = @{ "X-API-Key" = $env:API_KEY; "Content-Type" = "application/json" }
$b = @{ query = "Research Acme Corp: funding, news, pain points"; report_type = "sales_call_prep" } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post -Uri http://localhost:8000/research -Headers $h -Body $b
Invoke-WebRequest "http://localhost:8000/research/$($run.run_id)/report?format=md" -Headers $h -OutFile report.md
curl.exe -X POST http://localhost:8000/documents -H "X-API-Key: $env:API_KEY" -F "file=@C:\docs\q1.pdf" -F "doc_type=competitor_brief"
```
**bash:** `curl -X POST :8000/research -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" -d '{"query":"…"}'` · stream with `curl -N -H "X-API-Key: $API_KEY" :8000/research/$RUN_ID/stream`.
**Python:**
```python
import httpx, time
API, h = "http://localhost:8000", {"X-API-Key": "dev-key"}
rid = httpx.post(f"{API}/research", headers=h, json={"query": "Compare SaaS analytics pricing"}).json()["run_id"]
while (r := httpx.get(f"{API}/research/{rid}", headers=h).json())["status"] in ("queued", "running"):
    time.sleep(3)
print(r["outcome"], r["final_score"])
```

## 12. Implementation notes

- `main.py`: app factory, CORS (dashboard origin `http://localhost:8501` only), error handlers mapping to §3, request-ID middleware, **lifespan** (load embedding model once, load FAISS, consistency check, mark orphan runs `failed/INTERRUPTED`).
- Background execution: insert run row → `asyncio.create_task(run_service.execute(run_id))` → return 202.
- SSE: `StreamingResponse`/`sse-starlette` reads the per-run `EventBus` queue, replaying history first.
- Tests: `httpx.AsyncClient(app=app)` with a test DB and `FakeLLM` via dependency override.
- No stack traces in responses; secrets redacted in logs; max body size enforced.
- CPU-bound work (embeddings, FAISS) runs in `asyncio.to_thread`; DB access is async (asyncpg). Uvicorn runs with **one** worker (in-process EventBus and rate limiter).
