"""/documents: the internal knowledge base (docs/API.md section 7)."""
import json
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import text

from api.deps import Caller, authenticate, rate_limited
from api.errors import ApiError
from api.routers.research import iso
from services.document_service import DocumentError

router = APIRouter(prefix="/documents", tags=["documents"])
DocType = Literal["competitor_brief", "policy", "report", "other"]
COLS = "id, title, filename, doc_type, source_uri, num_chunks, metadata, ingested_at"


def doc(r: Any) -> dict[str, Any]:
    return {"document_id": str(r["id"]), "title": r["title"], "filename": r["filename"], "doc_type": r["doc_type"],
            "source_uri": r["source_uri"], "num_chunks": r["num_chunks"], "metadata": r["metadata"],
            "ingested_at": iso(r["ingested_at"])}


@router.post("", status_code=201)
async def upload(request: Request, file: UploadFile = File(...), title: str | None = Form(None),
                 doc_type: DocType = Form("other"), source_uri: str | None = Form(None),
                 metadata: str | None = Form(None), _: Caller = Depends(rate_limited)) -> dict[str, Any]:
    try:
        meta = json.loads(metadata) if metadata else {}
    except ValueError:
        meta = None
    if not isinstance(meta, dict):
        raise ApiError(422, "VALIDATION_ERROR", "metadata must be a JSON object",
                       [{"field": "metadata", "issue": "json_object", "message": "metadata must be a JSON object"}])
    limit = request.app.state.settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)  # never read more than the limit allows
    try:
        out = await request.app.state.documents.ingest(file.filename or "", data, title, doc_type, source_uri, meta)
    except DocumentError as e:
        raise ApiError(e.status, e.code, e.message) from None
    return {**out, "ingested_at": iso(out["ingested_at"])}


@router.get("")
async def list_documents(request: Request, doc_type: DocType | None = None, q: str | None = None,
                         limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                         _: Caller = Depends(authenticate)) -> dict[str, Any]:
    where = "deleted_at IS NULL AND (CAST(:dt AS text) IS NULL OR doc_type = :dt) AND (CAST(:q AS text) IS NULL OR title ILIKE :q)"
    p = {"dt": doc_type, "q": f"%{q}%" if q else None}
    async with request.app.state.sessionmaker() as s:
        total = (await s.execute(text(f"SELECT count(*) FROM documents WHERE {where}"), p)).scalar_one()
        rows = (await s.execute(text(f"SELECT {COLS} FROM documents WHERE {where} ORDER BY ingested_at DESC "
                                     "LIMIT :l OFFSET :o"), {**p, "l": limit, "o": offset})).mappings().all()
    return {"items": [doc(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@router.post("/reindex", status_code=202)
async def reindex(request: Request, _: Caller = Depends(authenticate)) -> dict[str, Any]:
    # shortcut: rebuilds before answering (seconds for a small knowledge base); move to a background task if it grows
    n = await request.app.state.documents.reindex()
    return {"status": "reindexed", "vectors": n}


@router.get("/{document_id}")
async def get_document(document_id: uuid.UUID, request: Request, _: Caller = Depends(authenticate)) -> dict[str, Any]:
    async with request.app.state.sessionmaker() as s:
        r = (await s.execute(text(f"SELECT {COLS} FROM documents WHERE id = :d AND deleted_at IS NULL"),
                             {"d": document_id})).mappings().first()
        if r is None:
            raise ApiError(404, "NOT_FOUND", "no such document")
        chunks = (await s.execute(text(
            "SELECT chunk_index, text, token_count FROM source_chunks WHERE document_id = :d AND run_id IS NULL "
            "ORDER BY chunk_index LIMIT 3"), {"d": document_id})).mappings().all()
    return {**doc(r), "first_chunks": [dict(c) for c in chunks]}


@router.delete("/{document_id}", status_code=202)
async def delete_document(document_id: uuid.UUID, request: Request, _: Caller = Depends(authenticate)) -> JSONResponse:
    if not await request.app.state.documents.delete(document_id):
        raise ApiError(404, "NOT_FOUND", "no such document")
    return JSONResponse({"status": "reindexed"}, status_code=202)
