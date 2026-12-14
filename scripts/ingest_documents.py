"""Ingest files into the internal knowledge base without the API server.

    python -m scripts.ingest_documents PATH [PATH ...] [--doc-type competitor_brief|policy|report|other]

PATH is a file or a folder (its .txt, .md, .pdf and .docx files). Duplicates and unreadable files are reported and
skipped. If the API server is running, call POST /documents/reindex afterwards (or restart it) so its in-memory index
picks up the new vectors.
"""
import argparse
import asyncio
from pathlib import Path

from config import get_settings
from db.session import make_engine, make_sessionmaker
from services.document_service import DOC_TYPES, EXTENSIONS, DocumentError, DocumentService
from services.embed_service import get_embedder
from tools.faiss_retriever import FaissRetriever


def files(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        out += sorted(f for f in p.rglob("*") if f.suffix.lower() in EXTENSIONS) if p.is_dir() else [p]
    return out


async def main(paths: list[str], doc_type: str) -> int:
    s = get_settings()
    engine = make_engine()
    svc = DocumentService(make_sessionmaker(engine), FaissRetriever(get_embedder(), s.faiss_index_path), s)
    failed = 0
    try:
        if await svc.ensure_consistent():
            print("the index did not match the database and was rebuilt")
        for f in files(paths):
            try:
                out = await svc.ingest(f.name, f.read_bytes(), doc_type=doc_type)
                print(f"ok    {f}  ->  {out['num_chunks']} chunks  ({out['document_id']})")
            except DocumentError as e:
                failed += 1
                print(f"skip  {f}  ->  {e.status} {e.code}: {e.message}")
            except OSError as e:
                failed += 1
                print(f"skip  {f}  ->  {e}")
        print(f"index now holds {svc.faiss.ntotal} vectors")
    finally:
        await engine.dispose()
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--doc-type", default="other", choices=DOC_TYPES)
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.paths, a.doc_type)))
