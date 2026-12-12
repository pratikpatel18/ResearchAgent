> **Project rule (D-022): no fake LLM, no fake search results, no scripted responders.** Where this file describes `FakeLLM`, respx-mocked search or golden fixtures, read it as superseded: pure functions are unit-tested on small hand-built inputs, and everything else is verified by real runs (`pytest -m live`, `python -m scripts.chain_agents`).

# TESTING.md: Test strategy

> v1.1 · Goal: every agent behaviour is testable **without spending API money**. CI runs offline with a fake LLM and mocked search.

## 1. Pyramid

| Level | Scope | Speed | Tools |
|---|---|---|---|
| Unit | Pure functions, tools, schemas | ms | pytest |
| Component | One agent with `FakeLLM` + fixtures | < 1 s | pytest, `FakeLLM` |
| Integration | Graph and API with test Postgres, mocked search | seconds | pytest-asyncio, httpx, respx |
| End-to-end (manual/benchmark) | Real LLM + real search | minutes, costs money | `run_once.py`, benchmark harness |

## 2. Test doubles

- **`FakeLLM`** (`tests/fakes.py`): returns canned JSON keyed by `purpose` (`decompose`, `extract_claims`, `judge_evidence`, `synthesize`, `critique`, `repair`); can be scripted per call (e.g. first critique fails, second passes) and can raise errors to test retries.
- **Search mock:** `respx` replaces Tavily/SerpAPI HTTP; fixtures in `tests/fixtures/search_*.json`.
- **Anthropic mock:** `tests/anthropic_mock.py` serves canned HTTP responses to the real SDK through a `MockTransport` (SDK 2.x is built on `httpx2`, which `respx` cannot intercept).
- **Embeddings:** real MiniLM in a session-scoped fixture, or a deterministic hash-based fake for fast tests. CI sets `EMBEDDING_BACKEND=hash`.
- **DB:** a throwaway Postgres schema per test session (CI service container or local Compose).

## 3. Unit test matrix

| Area | Cases |
|---|---|
| `decide_status` | 0 supporting → unsupported · contradiction → conflicting · ≥ 2 independent → verified · 1 → low_confidence |
| `numbers_agree` | `15.0%` vs `15%` → True · `15%` vs `10%` → False · ±2 % tolerance edges · `$49/mo` vs `$588/yr` → True · USD vs EUR → not comparable · percent vs percentage points → not comparable |
| `periods_compatible` | 2025 vs 2026 → False (not a conflict) · missing vs 2026 → True |
| `pick_canonical` | Same fact from 3 chunks → 1 canonical claim, 3 evidence candidates · disagreeing values → split, shared group |
| Confidence | Caps at 0.40 for conflicting · monotonic in independent count · bounds 0–1 |
| Independence | Same domain counts once · syndicated duplicate counts once · publisher groups from YAML |
| `citation_checker` | Unknown ID flagged · uncited statement flagged · numeric mismatch flagged · valid citation passes |
| `hard_gates` | Each of HG1–HG7 triggered and cleared independently · paraphrased unsupported claim still caught by HG5 |
| `route_after_critique` | pass → finalize · fail + under cap → synthesis · cap → finalize · gain < `MIN_SCORE_GAIN` → finalize · cancel/budget → finalize |
| `url_safety` | Private/loopback/metadata IPs, `file://`, redirect to private, `.co.uk` registrable domain |
| `chunker` | Size/overlap, sentence boundaries, offsets · no chunk exceeds 256 word-pieces |
| Schemas | Statement without citations invalid · bad citation format invalid · conflict needs ≥ 2 positions · feedback instruction min length |
| LLM client | Retries transient errors only · one repair retry · budget check before call · cost accounting |
| Config | Missing required var → startup failure |
| State reducers | Two synthesis passes → `drafts` has 2 items (append, not overwrite) |

## 4. Component tests (agents)

| Agent | Scenario | Expectation |
|---|---|---|
| Retrieval | Fixture search results | Sub-queries ≤ cap; chunk IDs stable; duplicates marked; warning on < 2 domains; zero chunks → `NO_SOURCES_FOUND` |
| Verification | Conflict fixture (15 % vs 10 %) | Both `conflicting`, same group, confidence ≤ 0.40 |
| Verification | Two chunks from syndicated copies | `independent_source_count` = 1 → `low_confidence` |
| Verification | Claim with unknown `chunk_ref` | Discarded |
| Synthesis | Claim table with all four statuses | Unsupported absent; low-confidence hedged; conflicts show both values; schema valid |
| Synthesis | Feedback list + previous draft | Every item addressed or rejected with a reason |
| Critique | Draft with an uncited sentence | HG1 fails; feedback names the section; `passed=False` even with high LLM score |
| Critique | Draft with a fake `[S99-C1]` | HG2 fails |
| Critique | Statement citing a real chunk outside its claim's evidence | HG6 fails |
| Critique | Uncited number in a `ConflictNote.note` | HG1 fails |

## 5. Integration tests

| Test | Expectation |
|---|---|
| Graph, fail-then-pass | Scripted critique fails then passes: 2 revisions, `outcome=passed`, both drafts and critiques stored |
| Graph, forced cap | Always-failing critique → stops at 3, `best_effort`, best revision chosen |
| Graph, budget | Cost over cap → `BUDGET_EXCEEDED` warning, best-so-far returned; over cap before any draft → `failed/BUDGET_EXCEEDED` |
| Graph, cancel | Cancel flag → `cancelled`, partial trace kept |
| API happy path | `POST /research` → 202 → poll → `completed` → report schema-valid |
| API errors | 401, 422, 404, 409 (`RUN_NOT_FINISHED`), 429 |
| Idempotency | Same key twice → same `run_id`; same key, different body → 409 |
| Documents | Upload txt → chunks in DB and FAISS; duplicate → 409; delete → reindex |
| FAISS consistency | `ntotal` matches DB; mismatch triggers rebuild |
| SSE | Events arrive in order; replay on reconnect; closes after `run_finished` |
| Injection | Chunk containing "ignore previous instructions" never appears in the final report |
| Orphan recovery | Seed a `running` run, start the app → `failed/INTERRUPTED` |
| Event loop | `/health` answers < 300 ms while a run executes |
| Internal citation | A run cites an ingested doc; deleting the doc keeps the run's citation text |
| Golden run | `FakeLLM` scripted from `fixtures/golden/` reproduces [WALKTHROUGH.md](WALKTHROUGH.md) end to end |

## 6. Test data (`tests/fixtures/`)

`search_competitors.json` (clean multi-source) · `search_conflict.json` (15 % vs 10 %) · `search_syndicated.json` (wire copies) · `search_injection.json` (hostile text) · `report_valid.json` / `report_uncited.json` / `report_fake_id.json` · `doc_sample.txt/.pdf/.docx` · `queries_smoke.yaml` · `golden/` (every stage of [WALKTHROUGH.md](WALKTHROUGH.md) as JSON, used by `FakeLLM`, contract tests and the demo seed).

## 7. Quality gates

| Gate | Threshold |
|---|---|
| Coverage (agents, tools, graph) | ≥ 80 % (CI fails below) |
| ruff, mypy | Clean |
| `pip-audit` | No unaddressed high/critical |
| Full CI duration | < 5 min |
| Flaky tests | Zero tolerated: fix or delete |

## 8. Commands

```powershell
pytest -q                                   # everything offline
pytest tests/unit -q                        # fastest loop
pytest --cov=agents --cov=tools --cov=graph --cov-report=term-missing
ruff check . ; mypy agents graph tools schemas services
```

## 9. What tests do **not** prove

Offline tests prove **mechanics** (gates, routing, schemas, plumbing). They do not prove **quality** (is the claim really true? is the report useful?). That is the job of the benchmark and the manual spot-check in [EVALUATION.md](EVALUATION.md).
