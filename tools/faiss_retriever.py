"""Persistent internal index (IndexFlatIP over normalised 384-d vectors) + in-memory ranking helper.

FAISS row number == source_chunks.faiss_id. Delete = rebuild (ids re-assigned). Sync core; async wrappers run in
threads behind one asyncio.Lock. Saves go to a temp file then os.replace (atomic).
"""
import asyncio
import os
from pathlib import Path

import faiss
import numpy as np

from services.embed_service import DIM, Embedder


class FaissRetriever:
    def __init__(self, embedder: Embedder, path: str | Path, min_score: float = 0.30):
        self.embedder, self.path, self.min_score = embedder, Path(path), min_score
        self.index: faiss.Index = faiss.IndexFlatIP(DIM)
        self._lock = asyncio.Lock()

    @property
    def ntotal(self) -> int:
        return int(self.index.ntotal)

    def add(self, texts: list[str]) -> list[int]:
        start = self.ntotal
        if texts:
            self.index.add(self.embedder.embed(texts))
        return list(range(start, start + len(texts)))

    def search(self, query: str, k: int = 5, min_score: float | None = None) -> list[tuple[int, float]]:
        if self.ntotal == 0:
            return []
        floor = self.min_score if min_score is None else min_score
        scores, ids = self.index.search(self.embedder.embed([query]), min(k, self.ntotal))
        return [(int(i), float(s)) for i, s in zip(ids[0], scores[0], strict=True) if i >= 0 and s >= floor]

    def rebuild(self, texts: list[str]) -> list[int]:
        """Replace the whole index (used after a document delete). Returns the new faiss ids 0..n-1."""
        self.index = faiss.IndexFlatIP(DIM)
        return self.add(texts)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        faiss.write_index(self.index, str(tmp))
        os.replace(tmp, self.path)

    def load(self) -> bool:
        if not self.path.exists():
            return False
        self.index = faiss.read_index(str(self.path))
        return True

    def is_consistent(self, db_count: int) -> bool:
        """Startup check: vectors in FAISS must equal chunks with a faiss_id in Postgres."""
        return self.ntotal == db_count

    # async wrappers: CPU work off the event loop, writes serialised
    async def aadd(self, texts: list[str]) -> list[int]:
        async with self._lock:
            ids = await asyncio.to_thread(self.add, texts)
            await asyncio.to_thread(self.save)
            return ids

    async def arebuild(self, texts: list[str]) -> list[int]:
        async with self._lock:
            ids = await asyncio.to_thread(self.rebuild, texts)
            await asyncio.to_thread(self.save)
            return ids

    async def asearch(self, query: str, k: int = 5, min_score: float | None = None) -> list[tuple[int, float]]:
        return await asyncio.to_thread(self.search, query, k, min_score)


def rank_by_similarity(embedder: Embedder, query: str, texts: list[str]) -> list[float]:
    """In-memory cosine scores of `texts` against `query` (run-scoped web chunks never enter the index)."""
    if not texts:
        return []
    return (embedder.embed(texts) @ embedder.embed([query])[0]).astype(float).tolist()


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))
