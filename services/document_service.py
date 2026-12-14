"""Internal knowledge base: ingest a document (extract -> chunk -> embed -> FAISS + Postgres), list, delete, reindex.

FAISS row number == source_chunks.faiss_id, so every change that touches the index holds one lock and leaves the index
and the database in step (a failed write rebuilds the index from the database, which is the system of record).
shortcut: one process only (the API runs one Uvicorn worker); a second process sharing the index file is not seen.
"""
import asyncio
import io
import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from config import Settings
from services.embed_service import token_counter
from tools.chunker import chunk_text
from tools.faiss_retriever import FaissRetriever
from tools.url_safety import content_hash

EXTENSIONS = (".txt", ".md", ".pdf", ".docx")
DOC_TYPES = ("competitor_brief", "policy", "report", "other")
MIN_PDF_CHARS = 20  # a PDF with less text than this per page is a scan (no text layer)


class DocumentError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def extract_text(filename: str, data: bytes) -> str:
    """Plain text of an upload. Raises DocumentError 415 for an unsupported type or a scanned PDF, 422 for an
    unreadable file."""
    ext = Path(filename or "").suffix.lower()
    if ext not in EXTENSIONS:
        raise DocumentError(415, "UNSUPPORTED_MEDIA_TYPE", f"{ext or 'no extension'}: only {', '.join(EXTENSIONS)}")
    try:
        if ext in (".txt", ".md"):
            return data.decode("utf-8-sig")
        if ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                raise DocumentError(422, "VALIDATION_ERROR", "the PDF is encrypted")
            pages = [p.extract_text() or "" for p in reader.pages]
            if sum(len(p.strip()) for p in pages) < MIN_PDF_CHARS * max(len(pages), 1):
                raise DocumentError(415, "UNSUPPORTED_MEDIA_TYPE",
                                    "the PDF has no text layer (a scan); OCR is not supported, upload a text PDF")
            return "\n\n".join(pages)
        from docx import Document

        d = Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs]
        parts += [" | ".join(c.text for c in row.cells) for t in d.tables for row in t.rows]
        return "\n\n".join(parts)
    except DocumentError:
        raise
    except Exception as e:
        raise DocumentError(422, "VALIDATION_ERROR", f"could not read the {ext} file: {type(e).__name__}") from e


class DocumentService:
    def __init__(self, sm: async_sessionmaker[Any], faiss: FaissRetriever, settings: Settings):
        self.sm, self.faiss, self.s = sm, faiss, settings
        self._lock = asyncio.Lock()
        self.status = "ready"  # "reindexing" while the index is being rebuilt (shown by /health)

    async def db_vector_count(self) -> int:
        async with self.sm() as s:
            return int((await s.execute(text(
                "SELECT count(*) FROM source_chunks c JOIN documents d ON d.id = c.document_id "
                "WHERE c.run_id IS NULL AND c.faiss_id IS NOT NULL AND d.deleted_at IS NULL"))).scalar_one())

    async def ensure_consistent(self) -> bool:
        """Startup: load the index; rebuild it from the database when the counts differ. True if it was rebuilt."""
        await asyncio.to_thread(self.faiss.load)
        if self.faiss.is_consistent(await self.db_vector_count()):
            return False
        await self.reindex()
        return True

    async def ingest(self, filename: str, data: bytes, title: str | None = None, doc_type: str = "other",
                     source_uri: str | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        if len(data) > self.s.max_upload_mb * 1024 * 1024:
            raise DocumentError(413, "PAYLOAD_TOO_LARGE", f"the file is over {self.s.max_upload_mb} MB")
        if doc_type not in DOC_TYPES:
            raise DocumentError(422, "VALIDATION_ERROR", f"doc_type must be one of {', '.join(DOC_TYPES)}")
        body = await asyncio.to_thread(extract_text, filename, data)
        if not body.strip():
            raise DocumentError(422, "VALIDATION_ERROR", "the file has no text")
        h = content_hash(body)
        count = await asyncio.to_thread(token_counter, self.s.embedding_backend, self.s.embedding_model)
        chunks = await asyncio.to_thread(chunk_text, body, count, self.s.chunk_size_tokens, self.s.chunk_overlap_tokens)
        title = (title or Path(filename).stem).strip()[:300] or "untitled"
        async with self._lock, self.sm() as s:
            if (await s.execute(text("SELECT id FROM documents WHERE content_hash = :h AND deleted_at IS NULL"),
                                {"h": h})).first():
                raise DocumentError(409, "DUPLICATE_DOCUMENT", "a document with the same content is already ingested")
            try:
                row = (await s.execute(text(
                    "INSERT INTO documents (title, filename, doc_type, source_uri, content_hash, num_chunks, metadata) "
                    "VALUES (:t, :f, :dt, :u, :h, :n, CAST(:m AS jsonb)) RETURNING id, ingested_at"),
                    {"t": title, "f": filename, "dt": doc_type, "u": source_uri, "h": h, "n": len(chunks),
                     "m": json.dumps(metadata or {})})).mappings().one()
            except IntegrityError as e:  # a concurrent upload of the same content won the race
                raise DocumentError(409, "DUPLICATE_DOCUMENT", "a document with the same content is already ingested") from e
            start = self.faiss.ntotal
            try:
                ids = await self.faiss.aadd([c.text for c in chunks])
                for c, fid in zip(chunks, ids, strict=True):
                    await s.execute(text(
                        "INSERT INTO source_chunks (document_id, chunk_index, text, token_count, char_start, char_end, "
                        "faiss_id, embedding_model) VALUES (:d, :i, :t, :n, :a, :b, :f, :m)"),
                        {"d": row["id"], "i": c.index, "t": c.text, "n": c.token_count, "a": c.char_start,
                         "b": c.char_end, "f": fid, "m": self.s.embedding_model})
                await s.commit()
            except BaseException:
                await s.rollback()
                if self.faiss.ntotal != start:  # vectors went in but the rows did not: put the index back in step
                    await self._rebuild_locked()
                raise
        return {"document_id": str(row["id"]), "title": title, "doc_type": doc_type, "num_chunks": len(chunks),
                "ingested_at": row["ingested_at"]}

    async def delete(self, document_id: uuid.UUID) -> bool:
        """Soft-delete (sources of past runs keep pointing at it) and drop its vectors. False if unknown."""
        async with self._lock, self.sm() as s:
            r = await s.execute(text("UPDATE documents SET deleted_at = now(), is_active = FALSE "
                                     "WHERE id = :d AND deleted_at IS NULL RETURNING id"), {"d": document_id})
            if r.first() is None:
                return False
            await s.execute(text("UPDATE source_chunks SET faiss_id = NULL WHERE document_id = :d AND run_id IS NULL"),
                            {"d": document_id})
            await s.commit()
            await self._rebuild_locked()
        return True

    async def reindex(self) -> int:
        async with self._lock:
            return await self._rebuild_locked()

    async def _rebuild_locked(self) -> int:
        """Rebuild FAISS from the active documents' chunks and renumber their faiss_id 0..n-1."""
        self.status = "reindexing"
        try:
            async with self.sm() as s:
                rows = (await s.execute(text(
                    "SELECT c.id, c.text FROM source_chunks c JOIN documents d ON d.id = c.document_id "
                    "WHERE c.run_id IS NULL AND d.deleted_at IS NULL ORDER BY d.ingested_at, c.document_id, c.chunk_index"
                ))).all()
                ids = await self.faiss.arebuild([r[1] for r in rows])
                await s.execute(text("UPDATE source_chunks SET faiss_id = NULL WHERE run_id IS NULL AND faiss_id IS NOT NULL"))
                for (cid, _), fid in zip(rows, ids, strict=True):
                    await s.execute(text("UPDATE source_chunks SET faiss_id = :f WHERE id = :c"), {"f": fid, "c": cid})
                await s.commit()
            return len(ids)
        finally:
            self.status = "ready"
