"""FastAPI app factory. One Uvicorn worker only: the event bus and rate limiter are in-process (docs/API.md section 12)."""
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from api import errors
from api.deps import RateLimiter, hash_key
from api.routers import documents, health, metrics, research, run_extras
from config import Settings, get_settings
from services.document_service import DocumentService
from services.logging_setup import setup_logging
from services.run_service import RunService
from tools.faiss_retriever import FaissRetriever

DASHBOARD_ORIGIN = "http://localhost:8501"
MAX_JSON_BODY = 1_000_000  # bytes; document uploads get their own MAX_UPLOAD_MB limit


def create_app(settings: Settings | None = None, service: RunService | None = None) -> FastAPI:
    """`service` is injectable so tests can choose the settings a real RunService runs with."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        s = settings or get_settings()
        setup_logging(s.log_level)
        svc = service or RunService.create(s)  # warm(): loads the embedding model and tokenizer once
        app.state.settings, app.state.service, app.state.sessionmaker = s, svc, svc.sm
        app.state.limiter, app.state.warm = RateLimiter(), True
        if svc.faiss is None:  # runs search the internal documents through this index (Retrieval reads deps.faiss)
            svc.faiss = FaissRetriever(svc.embedder, s.faiss_index_path)
        app.state.documents = DocumentService(svc.sm, svc.faiss, s)
        await app.state.documents.ensure_consistent()
        await svc.recover_orphans()
        async with svc.sm() as ses:  # the API_KEY env var seeds the first key
            await ses.execute(text("INSERT INTO api_keys (name, key_hash) VALUES ('default', :h) ON CONFLICT (key_hash) DO NOTHING"),
                              {"h": hash_key(s.api_key.get_secret_value())})
            await ses.commit()
        yield
        if service is None:
            await svc.aclose()

    app = FastAPI(title="Research Agent API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=[DASHBOARD_ORIGIN], allow_methods=["*"], allow_headers=["*"],
                       expose_headers=["X-Request-ID", "Retry-After"])

    @app.middleware("http")
    async def request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.request_id = f"req_{uuid.uuid4().hex[:8]}"
        # shortcut: trusts Content-Length; a chunked body without it is not capped, add a streaming cap with uploads.
        cap = (app.state.settings.max_upload_mb * 1024 * 1024 + 64_000 if request.url.path == "/documents"
               and request.method == "POST" else MAX_JSON_BODY)  # 64 KB for the multipart framing and form fields
        if int(request.headers.get("content-length") or 0) > cap:
            response = errors.envelope(request, 413, "PAYLOAD_TOO_LARGE", f"request body over {cap} bytes")
            response.headers["X-Request-ID"] = request.state.request_id
            return response
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        if (rate := getattr(request.state, "rate", None)):
            response.headers.setdefault("X-RateLimit-Limit", str(rate[0]))
            response.headers.setdefault("X-RateLimit-Remaining", str(rate[1]))
            response.headers.setdefault("X-RateLimit-Reset", str(rate[2]))
        return response

    errors.install(app)
    app.include_router(health.router)
    app.include_router(research.router)
    app.include_router(run_extras.router)
    app.include_router(metrics.router)
    app.include_router(documents.router)
    return app


app = create_app()  # `uvicorn api.main:app`; settings and the run service load lazily at startup
