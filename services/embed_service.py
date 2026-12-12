"""Embeddings (384-d, L2-normalised) and the matching token counter. CPU-bound: call via asyncio.to_thread."""
import asyncio
import hashlib
import re
from collections.abc import Callable
from functools import lru_cache
from typing import Any

import numpy as np

from config import Settings, get_settings

DIM = 384
_WORD = re.compile(r"\w+|[^\w\s]")


class Embedder:
    dim = DIM

    def __init__(self, settings: Settings):
        self.backend = settings.embedding_backend
        self.model_name = settings.embedding_model
        self._st: Any = None

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, DIM), dtype="float32")
        if self.backend == "hash":
            return np.stack([_hash_vec(t) for t in texts])
        if self._st is None:
            from sentence_transformers import SentenceTransformer  # needs: pip install -e ".[embeddings]"

            self._st = SentenceTransformer(self.model_name)
        return np.asarray(self._st.encode(texts, normalize_embeddings=True), dtype="float32")

    async def aembed(self, texts: list[str]) -> np.ndarray:
        return await asyncio.to_thread(self.embed, texts)


def _hash_vec(text: str) -> np.ndarray:
    """Deterministic offline fake: signed hashed bag-of-words. Similar texts -> high cosine."""
    v = np.zeros(DIM, dtype="float32")
    for w in re.findall(r"\w+", text.lower()):
        h = int.from_bytes(hashlib.blake2b(w.encode(), digest_size=8).digest(), "big")
        v[h % DIM] += 1.0 if (h >> 63) & 1 else -1.0
    n = float(np.linalg.norm(v))
    return v / n if n else v


@lru_cache
def get_embedder() -> Embedder:
    return Embedder(get_settings())


def approx_token_count(text: str) -> int:
    return len(_WORD.findall(text))


@lru_cache
def token_counter(backend: str | None = None, model: str | None = None) -> Callable[[str], int]:
    """Counts word-pieces with the embedding model's own tokenizer (hash backend: word/punct approximation)."""
    s = get_settings()
    backend, model = backend or s.embedding_backend, model or s.embedding_model
    if backend == "hash":
        return approx_token_count
    from tokenizers import Tokenizer

    tok = Tokenizer.from_pretrained(model)
    tok.no_truncation()  # the hub config truncates at 128, which would cap every count at 128
    tok.no_padding()
    return lambda t: len(tok.encode(t, add_special_tokens=False).ids)
