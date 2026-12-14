"""GET /health: liveness and readiness. No auth, and it never calls an external API."""
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    st, settings = request.app.state, request.app.state.settings
    try:
        async with st.sessionmaker() as s:
            await s.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001 - any failure means "not ready"
        db_ok = False
    llm_key = settings.groq_api_key if settings.llm_provider == "groq" else settings.gemini_api_key
    docs = getattr(st, "documents", None)
    vectors = docs.faiss.ntotal if docs else 0
    consistent = bool(docs and db_ok and docs.faiss.is_consistent(await docs.db_vector_count()))
    faiss = {"status": docs.status if docs else "not_loaded", "vectors": vectors, "consistent_with_db": consistent,
             "path_exists": Path(settings.faiss_index_path).exists()}
    checks = {"database": "ok" if db_ok else "down", "faiss": faiss,
              "embedding_model": "loaded" if getattr(st, "warm", False) else "not_loaded",
              "llm_configured": bool(llm_key.get_secret_value()),
              "search_configured": bool(settings.tavily_api_key.get_secret_value())}
    ready = db_ok and checks["embedding_model"] == "loaded" and consistent  # API.md: 503 if DB or FAISS is not ready
    return JSONResponse({"status": "ok" if ready else "degraded", "version": "0.1.0", "checks": checks},
                        status_code=200 if ready else 503)
