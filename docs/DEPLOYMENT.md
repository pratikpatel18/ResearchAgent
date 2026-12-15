# DEPLOYMENT.md: Run, configure, deploy, operate

> v1.1 · Target: Windows 11 + Docker Desktop (WSL2). Linux works the same. Config reference: [PROJECT_SPECS.md](PROJECT_SPECS.md) §8.

## 1. Environments

| Env | How | Purpose |
|---|---|---|
| **Local dev** | venv + `uvicorn` + `streamlit`; Postgres in Docker | Fast iteration, debugger |
| **Compose (default)** | `docker compose up -d --build` | Demo, benchmark, recruiter-ready |
| **CI** | GitHub Actions + Postgres service, mocked LLM | Quality gate, no API spend |
| **Cloud (optional)** | Single VM with Compose, or AWS/GCP/Azure container service | Public demo |

## 2. Prerequisites

Windows 11 · Docker Desktop (WSL2 backend, ≥ 4 GB RAM allocated) · Git · Python 3.11+ (local dev only) · API keys: **Groq** (LLM) and **Tavily** (web search; SerpAPI optional). Free ports: 8000, 8501 (5432 only for local dev).

## 3. First-time setup

```powershell
git clone https://github.com/pratikpatel18/ResearchAgent.git
cd ResearchAgent
copy .env.example .env
notepad .env          # set GROQ_API_KEY, TAVILY_API_KEY, POSTGRES_PASSWORD, API_KEY
docker compose up -d --build
docker compose ps     # postgres, api, dashboard: all "healthy"
docker compose exec api python -m scripts.seed_demo_data   # optional: one recorded real run, zero API spend
```
Open http://localhost:8501. The first build takes several minutes (CPU-only PyTorch and the ~90 MB embedding model are baked into the API image); later builds reuse those layers.

### Local development (without Docker for the app)

```powershell
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev,embeddings]"     # [embeddings] adds sentence-transformers (PyTorch)
docker compose -f docker-compose.dev.yml up -d     # database only (Phase 1+)
# .env must contain POSTGRES_HOST=localhost
uvicorn api.main:app --reload --port 8000
streamlit run dashboard/app.py          # separate terminal
```

## 4. `.env.example`

The repo's [`.env.example`](../.env.example) is the reference: every setting with a safe default and a comment where
it matters. Groq free tier: keep `LLM_TPM_LIMIT=8000` (per-minute throttle) and `RUN_TIMEOUT_SECONDS=3600`.
`.env` is git-ignored and excluded from Docker builds (`.dockerignore`); the containers get it at run time via `env_file`.

## 5. Docker Compose ([`docker-compose.yml`](../docker-compose.yml))

| Service | Image | Port | Data |
|---|---|---|---|
| `postgres` | `postgres:16-alpine`, schema applied on first start | not published | `pg_data` |
| `api` | `docker/api.Dockerfile` | 8000 | `faiss_data` → `/data/faiss`, `hf_cache` → `/data/hf_cache` |
| `dashboard` | `docker/dashboard.Dockerfile` | 8501 | none (talks only to `http://api:8000`) |

- Project name `researchagent-stack`, so the full stack never replaces the dev database container from
  `docker-compose.dev.yml` (project `researchagent`, port 5432). Both can run at once.
- Healthchecks: Postgres `pg_isready`; API `/health` (database + FAISS consistent with the DB); dashboard
  `/_stcore/health`. The API waits for a healthy database, the dashboard for a healthy API.
- Published ports are bound to `127.0.0.1` and `[::1]` (this machine only; both, because Windows resolves `localhost` to `::1` first and a refused port costs ~2 s per connection). Before exposing the API on a network: set strong
  `API_KEY` and `POSTGRES_PASSWORD`, put TLS in front, and consider `docs_url=None` (SECURITYCHECK.md §6).
- `api` and `dashboard` run with a read-only root filesystem and an in-memory `/tmp`; the code is owned by root, so
  the `app` user can write only the data volumes. The API image runs offline from Hugging Face (`HF_HUB_OFFLINE=1`).
- **Named volumes** (not Windows bind mounts): faster, no permission issues. One API worker: the event bus, rate
  limiter and run queue live in-process.

## 6. Dockerfiles

- Base `python:3.11.18-slim-bookworm`, pinned by digest. Both images run as non-root user `app` (uid 10001).
- **API:** pip and setuptools upgraded → CPU-only torch from `download.pytorch.org/whl/cpu` → dependencies read from
  `pyproject.toml` (installed before the source is copied, so code changes rebuild in seconds) → `/data/faiss` and
  `/data/hf_cache` owned by `app` → MiniLM pre-downloaded into `HF_HOME=/data/hf_cache` (an empty named volume is
  filled from the image on first mount) → source → `uvicorn api.main:app --workers 1`.
- **Dashboard:** only `streamlit` and `httpx`, plus `dashboard/` and the demo seed file.
- `.gitattributes` keeps Dockerfiles, shell scripts and YAML in LF line endings.

## 7. Everyday commands

| Task | Command |
|---|---|
| Start / rebuild | `docker compose up -d --build` |
| Status | `docker compose ps` |
| Logs | `docker compose logs -f api` |
| Restart one service | `docker compose restart api` |
| Shell in API | `docker compose exec api bash` |
| psql | `docker compose exec postgres psql -U research -d research` |
| Stop (keep data) | `docker compose down` |
| **Wipe all data** | `docker compose down -v` (schema re-applies on next `up`) |
| Tests | `pytest -q` |
| Benchmark | `python -m scripts.run_benchmark` or `python -m benchmarks.run_benchmark` |

## 8. Persistence, backup and restore

| Data | Location | Backup |
|---|---|---|
| Runs, claims, reports, traces | Postgres `pg_data` | **Required** |
| Internal vectors | `faiss_data` | Optional; rebuildable via `POST /documents/reindex` |
| Embedding model cache | `hf_cache` | Not needed |

```powershell
# backup
docker compose exec -T postgres pg_dump -U research -Fc research > backup_$(Get-Date -Format yyyyMMdd).dump
# restore
Get-Content backup_YYYYMMDD.dump -AsByteStream | docker compose exec -T postgres pg_restore -U research -d research --clean --if-exists
```
(Use `cmd /c "... > file"` or run inside WSL if PowerShell re-encodes the dump.) After a restore, call `POST /documents/reindex`.

## 9. CI/CD ([`.github/workflows/ci.yml`](../.github/workflows/ci.yml))

On every push and pull request: Ubuntu, Python 3.11, a Postgres 16 service container, `EMBEDDING_BACKEND=hash` (CI
installs `.[dev]` without PyTorch). Steps: upgrade pip and setuptools (Python 3.11 ships versions with known CVEs) →
`pip install -e ".[dev]"` → apply `db/schema.sql` → `ruff check .` → `mypy api agents graph tools schemas services
dashboard config.py` → `pytest` with coverage ≥ 65 % (raised to 80 % in Phase 15) → `pip-audit`.
CI makes **no LLM or search calls** (`live` tests are deselected); read-endpoint and dashboard tests load the recorded
real run from `db/seed/`. Secrets only in GitHub Actions secrets, never in the repo. Release: tag `v1.0.0` after the
checklist below.

## 10. Release checklist

- [ ] `docker compose down -v && docker compose up -d --build` works on a clean machine
- [ ] Demo seed works; one real run completes end to end
- [ ] CI green; no `.env` in git history; `git grep -i "sk-\|api_key="` returns no secrets
- [ ] [SECURITYCHECK.md](SECURITYCHECK.md) gate passed
- [ ] Benchmark metrics filled in README; limitations listed
- [ ] Architecture diagram + demo GIF in README
- [ ] Tag `v1.0.0`

## 11. Operations

| Topic | Practice |
|---|---|
| Health | `GET /health` (DB, FAISS consistency, model loaded, config present) |
| Logs | JSON to stdout; filter by `run_id` |
| Cost | `SELECT sum(total_cost_usd) FROM research_runs WHERE created_at > now() - interval '1 day'` |
| Stuck runs | Startup marks orphans `failed/INTERRUPTED`; or `POST /research/{id}/cancel` |
| Upgrades | Rebuild images; schema changes via Alembic (V1+) |
| Rotate API key | Insert a new hashed key, switch clients, set `revoked_at` on the old one |

## 12. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `api` unhealthy at start | Embedding model downloading | Wait ≤ 90 s; `docker compose logs api` |
| `connection refused` to DB | Wrong `POSTGRES_HOST` | `postgres` in Compose, `localhost` locally |
| Schema missing | Volume existed before schema mounted | `docker compose down -v`, then up |
| `exec format error` / `\r` in scripts | CRLF line endings | `.gitattributes`: `*.sh text eol=lf`; re-checkout |
| Port already in use | Another service on 8000/8501 | Change published ports |
| 401 from API | Wrong `X-API-Key` | Match `.env` `API_KEY` (restart API after change) |
| 429 `RATE_LIMITED` | Throttle | Wait or raise `RATE_LIMIT_PER_MINUTE` |
| Slow first search | Cold model/connection | Normal on first call |
| Run ends `BUDGET_EXCEEDED` | Cost cap | Raise `max_cost_usd` (≤ `RUN_MAX_COST_USD`) |
| FAISS/DB count mismatch | Crash mid-ingest | `POST /documents/reindex` |
| Out-of-memory in build | Docker Desktop limits | Raise memory in settings; use CPU-only torch wheel |
| `PermissionError` on `/data/...` | Volume created before the image did `chown` | `docker compose down -v` (wipes data) or `docker compose exec -u root api chown -R app /data` |
| SSE or `/health` stalls during a run | CPU work on the event loop | Make sure embedding/FAISS calls go through `asyncio.to_thread` |

## 13. Production path (optional)

Single VM + Compose behind **Caddy/Nginx with HTTPS**, firewall exposing only 443 · managed Postgres (RDS / Cloud SQL / Azure DB) · secrets from a manager (AWS Secrets Manager / GCP Secret Manager / Azure Key Vault) · container registry + CI deploy · queue workers (Celery + Redis) · OpenTelemetry + Grafana · scheduled `pg_dump` to object storage · real auth (OAuth/SSO). See [ARCHITECTURE.md](ARCHITECTURE.md) §14.
