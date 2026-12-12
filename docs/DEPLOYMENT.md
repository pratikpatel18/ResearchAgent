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

Windows 11 · Docker Desktop (WSL2 backend, ≥ 4 GB RAM allocated) · Git · Python 3.11+ · VS Code · API keys: **Anthropic**, **Tavily** (SerpAPI optional). Free ports: 8000, 8501 (5432 only for local dev). The `anthropic` SDK version is pinned in `pyproject.toml`; check its structured-output and temperature support once in Phase 0 and record it in [DECISIONS.md](DECISIONS.md).

## 3. First-time setup

```powershell
git clone https://github.com/pratikpatel18/multi-agent-research.git
cd multi-agent-research
copy .env.example .env
notepad .env          # set ANTHROPIC_API_KEY, TAVILY_API_KEY, POSTGRES_PASSWORD, API_KEY
docker compose up -d --build
docker compose ps     # all services should be healthy
python -m scripts.seed_demo_data   # optional: demo data, zero API spend
```
First build downloads the embedding model (~90 MB) into the `hf_cache` volume; later starts are fast.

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

```ini
ANTHROPIC_API_KEY=
LLM_MODEL=claude-sonnet-5-5
LLM_MODEL_FAST=claude-haiku-5-5
# Leave false unless you confirmed (Phase 0) that the pinned SDK and model accept temperature
LLM_SEND_TEMPERATURE=false
PRICE_IN_PER_MTOK=0
PRICE_OUT_PER_MTOK=0
PRICE_FAST_IN_PER_MTOK=0
PRICE_FAST_OUT_PER_MTOK=0
TAVILY_API_KEY=
SERPAPI_API_KEY=
# Docker Compose overrides this to "postgres"; use localhost when running Python on your machine
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=research
POSTGRES_USER=research
POSTGRES_PASSWORD=change-me
API_KEY=change-me-long-random
# sentence_transformers = real model (pip install -e ".[embeddings]"); hash = offline fake for tests/demos
EMBEDDING_BACKEND=sentence_transformers
EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
FAISS_INDEX_PATH=/data/faiss/internal.index
CHUNK_SIZE_TOKENS=250
CHUNK_OVERLAP_TOKENS=40
TOP_K_PER_SUBQUERY=8
MAX_SUBQUERIES=5
MIN_INDEPENDENT_SOURCES=2
MAX_CLAIMS=60
EXTRACT_CHUNKS_PER_CALL=10
MAX_CLAIM_CLUSTERS=25
JUDGE_CLUSTERS_PER_CALL=5
CRITIQUE_PASS_THRESHOLD=0.80
MAX_REVISIONS=3
MIN_SCORE_GAIN=0.01
RUN_TIMEOUT_SECONDS=600
RUN_MAX_COST_USD=1.00
RATE_LIMIT_PER_MINUTE=10
MAX_CONCURRENT_RUNS=2
MAX_QUEUED_RUNS=5
MAX_UPLOAD_MB=10
ALLOW_QUERY_API_KEY=false
TRACE_FULL_PROMPTS=false
LOG_LEVEL=INFO
```
Confirm model IDs and prices on Anthropic's docs before benchmarking. `.env` is git-ignored; `.env.example` has **no real secrets**.

## 5. Docker Compose

```yaml
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: ${POSTGRES_DB}
      POSTGRES_USER: ${POSTGRES_USER}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    volumes:
      - pg_data:/var/lib/postgresql/data
      - ./db/schema.sql:/docker-entrypoint-initdb.d/01_schema.sql:ro
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${POSTGRES_USER} -d ${POSTGRES_DB}"]
      interval: 5s
      timeout: 3s
      retries: 10
    networks: [research_net]          # no published port by default

  api:
    build: { context: ., dockerfile: docker/api.Dockerfile }
    env_file: .env
    environment: { POSTGRES_HOST: postgres, HF_HOME: /data/hf_cache }
    ports: ["8000:8000"]
    volumes:
      - faiss_data:/data/faiss
      - hf_cache:/data/hf_cache
    depends_on: { postgres: { condition: service_healthy } }
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request;urllib.request.urlopen('http://localhost:8000/health')"]
      interval: 15s
      timeout: 5s
      retries: 5
      start_period: 90s
    restart: unless-stopped
    networks: [research_net]

  dashboard:
    build: { context: ., dockerfile: docker/dashboard.Dockerfile }
    environment: { API_BASE_URL: http://api:8000, API_KEY: ${API_KEY} }
    ports: ["8501:8501"]
    depends_on: { api: { condition: service_healthy } }
    restart: unless-stopped
    networks: [research_net]

volumes: { pg_data: {}, faiss_data: {}, hf_cache: {} }
networks: { research_net: {} }
```
Use **named volumes** (not Windows bind mounts) for Postgres/FAISS: faster and no permission issues. Single API worker: the `EventBus` and rate limiter are in-process. The API runs as non-root `app`, so the model cache lives at `/data/hf_cache`, not `/root/.cache` (which `app` cannot read). An empty named volume is initialised from the image's contents on first mount, so the pre-downloaded model and the `chown` carry over.

## 6. Dockerfiles (outline)

**`docker/api.Dockerfile`:** `python:3.11-slim` (pinned) → install **CPU-only torch** from `https://download.pytorch.org/whl/cpu` (keeps the image small) → install deps from `pyproject.toml` → create non-root user `app` → `mkdir -p /data/faiss /data/hf_cache && chown -R app /data` → `ENV HF_HOME=/data/hf_cache` → `USER app` → pre-download the embedding model → copy source → `EXPOSE 8000` → `CMD uvicorn api.main:app --host 0.0.0.0 --port 8000 --workers 1`.
**`docker/dashboard.Dockerfile`:** `python:3.11-slim` → `pip install streamlit httpx pandas` → copy `dashboard/` → non-root → `CMD streamlit run app.py --server.port 8501 --server.address 0.0.0.0`.
Both: `.dockerignore` excludes `.env`, `.git`, `data/`, `__pycache__`, tests; pin base-image versions; keep scripts/Dockerfiles in **LF** line endings.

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

## 9. CI/CD (`.github/workflows/ci.yml`)

```yaml
name: ci
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    services:
      postgres:
        image: postgres:16-alpine
        env: { POSTGRES_DB: research, POSTGRES_USER: research, POSTGRES_PASSWORD: ci }
        ports: ["5432:5432"]
        options: >-
          --health-cmd "pg_isready -U research" --health-interval 5s --health-timeout 3s --health-retries 10
    env:
      POSTGRES_HOST: localhost
      POSTGRES_PASSWORD: ci
      ANTHROPIC_API_KEY: test
      TAVILY_API_KEY: test
      API_KEY: ci-key
      EMBEDDING_BACKEND: hash      # CI installs .[dev] without the embeddings extra
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11", cache: pip }
      - run: pip install -e ".[dev]"
      - run: psql postgresql://research:ci@localhost/research -f db/schema.sql
      - run: ruff check .
      - run: mypy agents graph tools schemas services
      - run: pytest -q --cov=agents --cov=tools --cov=graph --cov-fail-under=80
      - run: pip-audit
```
CI makes **no real LLM/search calls**. Optional job: build both Docker images. Secrets only in GitHub Actions secrets, never in the repo. Release: tag `v1.0.0` after the checklist below.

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
