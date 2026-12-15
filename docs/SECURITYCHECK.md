# SECURITYCHECK.md: Threat model and security checklist

> v1.1 · Scope: a single-tenant demo/portfolio system that calls paid external APIs and reads untrusted web content. Tick every box before tagging a release.

## 1. Assets and trust boundaries

| Asset | Why it matters |
|---|---|
| API keys (Groq, Tavily, SerpAPI) | Financial loss or a used-up quota if leaked |
| System API key / DB credentials | Access to reports and data |
| Internal documents in the KB | Confidentiality |
| Report integrity | Trust is the product |

**Untrusted inputs:** user queries · web pages/snippets from search · uploaded documents · LLM output. **Trusted:** server code, config, prompts.

## 2. Threat model

| # | Threat | Where | Mitigation | Verified by |
|---|---|---|---|---|
| T1 | **Indirect prompt injection** ("ignore previous instructions…" in a web page) | Retrieval → agents | `<untrusted_source>` delimiters; "data, not instructions" rule; agents have **no side-effecting tools**; synthesis sees claims only; schema validation; deterministic citation checker | Injection fixture test |
| T2 | **Direct prompt injection** via query | `POST /research` | Query is data in a fixed template; length cap; output schema-validated | Test |
| T3 | **SSRF** via URLs from search results | `url_safety`, fetching | The MVP does not fetch pages (Tavily returns content), which removes most of this surface. URLs are still validated before storage, and any future fetcher must: allow only http(s); block private/loopback/link-local/cloud-metadata IPs; re-validate after redirects; apply timeouts and size caps | Unit tests (127.0.0.1, 169.254.169.254, 10.x, `file://`) |
| T4 | **Secret leakage** (repo, logs, traces, errors) | Everywhere | `.env` ignored; Settings loader; log redaction; no keys in traces; no stack traces to clients | Git-history scan, log test |
| T5 | **Unauthorised API use** | All endpoints | `X-API-Key`, SHA-256 hashed, constant-time compare; `/health` only open route | Tests |
| T6 | **Abuse / cost exhaustion** | `POST /research` | Rate limit, `MAX_CONCURRENT_RUNS`, per-run USD cap, timeout, loop cap, sub-query cap | API tests; live budget/timeout tests |
| T7 | **Malicious file upload** | `/documents` | Extension + size limits; text extraction only (no execution); parse in try/except; filenames never used as paths | Tests |
| T8 | **SQL injection** | DB layer | Parameterised queries / SQLAlchemy only | Code review + grep |
| T9 | **Data exposure via SSE query key** | Stream | `?api_key=` off by default; key not logged | Config test |
| T10 | **Hallucinated or fake citations** | Report | Deterministic checker, hard gates HG1–HG7 | Gate tests |
| T11 | **Dependency vulnerabilities / supply chain** | Build | Pinned versions; `pip-audit` in CI; Dependabot; pinned base images | CI |
| T12 | **Container breakout / over-privilege** | Docker | Non-root user; Postgres not published; minimal images; no secrets in layers | Image inspection |
| T13 | **Sensitive data in third-party calls** | LLM/search | Documented: queries and retrieved text go to providers; don't ingest confidential docs unless acceptable | README note |
| T14 | **Stored XSS in dashboard** (report text) | Streamlit | Render untrusted text as plain text/escaped Markdown; no `unsafe_allow_html` on source text | Manual test |
| T15 | **Event-loop starvation (self-DoS)** | API process | CPU work in threads; queue cap; per-run caps | `/health` latency test during a run |

## 3. Pre-release checklist

Walked through on 2026-12-15 (Phase 16). Each tick names its evidence; open items say what they wait for.

### Secrets and configuration
- [x] `.env` and `data/` in `.gitignore` and `.dockerignore` (both images checked: no `.env` inside)
- [x] `.env.example` contains **no real values** (placeholders only)
- [x] Git history scanned (all 36 commits): `.env` never committed; no real Groq, Tavily or SerpAPI key, no `gsk_`/`xai-`/`AIza`/`sk-`/`ghp_` key and no private key anywhere; the one `tvly-` match is a made-up string in a redaction unit test
- [x] Startup fails fast on missing required settings (`test_missing_required_env_names_variable`)
- [x] Any key exposed during development has been **rotated**: provider keys were never committed; the public `.env.example` placeholders for `API_KEY` and `POSTGRES_PASSWORD` were replaced on 2026-12-15 (random 43-character values), the database role password changed in both databases, and the placeholder API key revoked there (it now gets 401 `KEY_REVOKED`)

### Authentication and API
- [x] Every route except `/health` requires a key: all 19 API routes return 401 without one; FastAPI's schema pages (`/docs`, `/redoc`, `/openapi.json`) are open (accepted, §6); a test fails if any other route opens (`test_security.py`)
- [x] Keys stored hashed (SHA-256, `hmac.compare_digest`); revoked keys rejected (`test_missing_wrong_and_revoked_keys_are_401`)
- [x] Rate limit and concurrency cap tested (429 + `Retry-After`; full queue 429)
- [x] CORS restricted to the dashboard origin (preflight from another origin gets no allow header: `test_cors_answers_only_the_dashboard_origin`)
- [x] Error responses use the standard envelope without stack traces (`test_every_error_uses_the_envelope_and_never_leaks_a_stack_trace`)
- [x] Request body and upload size limits enforced (413 tests; query over 2,000 characters is 422)

### Input and output
- [x] Pydantic validation on every request (typed bodies and query parameters; 422 tests)
- [x] Parameterised SQL everywhere: every f-string in SQL inserts only constant column lists, fixed filter fragments or table names from a fixed list; every user value is a bound `:parameter` (reviewed 2026-12-15)
- [x] Dashboard renders untrusted text safely (no `unsafe_allow_html`; `esc` tested on a hostile string; excerpts as plain text)

### LLM and retrieval
- [x] Untrusted text is always tagged and each prompt states the rule: `<question>` (retrieval), `<untrusted_source>` (verification, the only prompt that sees raw web text), `<claim_table>` (synthesis), `<report>` (critique)
- [x] No agent has tools that send email, write files, or call arbitrary URLs (code search: no smtp, file writes, subprocess or ad-hoc HTTP in `agents/`, `graph/`, `services/`, `tools/`)
- [x] **Injection test passes** on real Groq (`tests/live/test_injection_live.py`, 2026-12-15: no marker in claims or report, no invented citation, injected "verified / confidence 1.0" ignored)
- [x] SSRF tests pass (private IPs, metadata IP, redirects, `file://`: `test_url_safety.py`)
- [x] Per-run budget, timeout and loop cap tested (live budget/timeout tests in `test_gaps_live.py`; loop cap in `test_graph_pure.py`)

### Infrastructure
- [x] Containers run as non-root (`app`, uid 10001); Postgres port not published
- [x] Base images pinned by digest; `pip-audit` clean
- [x] Healthchecks defined; logs contain no secrets: canary values for every secret setting are searched in the logs, responses and stored rows of a run (`test_no_secret_reaches_logs_responses_or_the_database_during_a_run`); on the running stack a key in a URL is logged as `api_key=[REDACTED]`
- [ ] `/health` answers in < 300 ms while a run is executing (needs a real run; checked with the next live run)
- [x] Containers can write only `/data/faiss` and `/data/hf_cache` (plus an in-memory `/tmp`): read-only root filesystem, source owned by root (checked with `touch` in both running containers)

### Data and privacy
- [x] Retention policy documented (90 days, §7)
- [x] README states what leaves the machine (README "What data leaves your machine")
- [x] Delete endpoints work for runs and documents (cascade and FAISS tests)

### Fixed during this walk-through
- `setup_logging()` was never called: the JSON format and secret redaction did not run on real logs. Now called at startup; it also redacts uvicorn's access and error logs (keys in a URL query) and covers Groq keys (`gsk_`) and provider organisation ids.
- Provider error text (with the Groq organisation id) was stored in run errors, events, traces and the LLM-call ledger and served by the API: now redacted at every write (`test_provider_keys_and_org_ids_are_redacted_wherever_error_text_is_stored`). Rows written before this fix still hold it (owner may scrub them).
- Ports 8000, 8501 and the dev database's 5432 were published on all network interfaces: now bound to `127.0.0.1`.
- Containers could rewrite their own code: source now owned by root, root filesystem read-only.

## 4. Security tests to automate

| Test | Expected |
|---|---|
| Request without key / wrong key / revoked key | 401 |
| 11 POSTs in a minute | 429 on the 11th |
| `is_safe_url("http://169.254.169.254/")`, `127.0.0.1`, `10.0.0.5`, `file:///etc/passwd` | all rejected |
| Redirect to a private IP | blocked |
| Upload `.exe` renamed `.txt` with binary content | rejected/safe failure |
| Chunk with injection text | Not in the final report |
| Log capture during a run | No key patterns (`sk-`, `tvly-`) |
| Oversized query / upload | 422 / 413 |

## 5. Incident response (leaked key)

1. Revoke the key at the provider immediately.
2. Generate a new key; update `.env`/secrets; restart services.
3. Rewrite git history if committed (`git filter-repo`) and force-push; assume the old key is burned regardless.
4. Check provider usage logs for abuse; note the incident.

## 6. Accepted risks (documented)

- The LLM judge can be fooled; mitigated by deterministic checks, not eliminated.
- Static API key for the MVP (no per-user identity); production needs OAuth/SSO.
- Query and retrieved text are sent to third-party providers.
- Search results may contain misinformation; verification measures **agreement**, not truth.
- FastAPI's schema pages (`/docs`, `/redoc`, `/openapi.json`) need no key: they describe the API's shape only, which is public in the repository anyway; set `docs_url=None` before exposing the API beyond this machine.
- `DELETE` and `cancel` are open to any valid key (single tenant).

## 7. Retention

Runs, reports, traces and LLM-call records are kept **90 days**, internal documents until deleted. There is no automatic
purge (single-user demo); apply the policy with `DELETE /research/{id}` per run, or in bulk:
`DELETE FROM research_runs WHERE created_at < now() - interval '90 days';` (every run table cascades from `research_runs`).
