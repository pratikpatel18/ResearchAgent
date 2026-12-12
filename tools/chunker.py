"""Sentence-aware chunker. Each chunk is an exact slice text[char_start:char_end]; none exceeds `size` tokens."""
import re
from collections.abc import Callable
from dataclasses import dataclass

_SENT = re.compile(r"[^.!?\n]*[.!?]+[\"')\]]*\s*|[^.!?\n]+\n?|\n+")


@dataclass
class Chunk:
    index: int
    text: str
    char_start: int
    char_end: int
    token_count: int


def _spans(text: str) -> list[tuple[int, int]]:
    """Sentence spans covering the text; whitespace-only spans dropped."""
    return [(m.start(), m.end()) for m in _SENT.finditer(text) if text[m.start():m.end()].strip()]


def _split_long(text: str, a: int, b: int, size: int, count: Callable[[str], int]) -> list[tuple[int, int]]:
    """A sentence longer than `size`: cut on word boundaries into windows that fit."""
    words = [(a + m.start(), a + m.end()) for m in re.finditer(r"\S+", text[a:b])]
    out: list[tuple[int, int]] = []
    start = 0
    while start < len(words):
        end = start + 1
        while end < len(words) and count(text[words[start][0]:words[end][1]]) <= size:
            end += 1
        out.append((words[start][0], words[end - 1][1]))
        start = end
    return out


def chunk_text(text: str, count: Callable[[str], int], size: int = 250, overlap: int = 40) -> list[Chunk]:
    if overlap >= size:
        raise ValueError("overlap must be smaller than size")
    spans: list[tuple[int, int]] = []
    for a, b in _spans(text):
        spans += _split_long(text, a, b, size, count) if count(text[a:b].strip()) > size else [(a, b)]
    sizes = [count(text[a:b].strip()) for a, b in spans]

    chunks: list[Chunk] = []
    i = 0
    while i < len(spans):
        j, total = i, 0
        while j < len(spans) and (j == i or total + sizes[j] <= size):
            total += sizes[j]
            j += 1
        a, b = spans[i][0], spans[j - 1][1]
        body = text[a:b].rstrip()
        chunks.append(Chunk(len(chunks), body, a, a + len(body), count(body)))
        if j >= len(spans):
            break
        # next chunk restarts with trailing sentences worth <= overlap tokens (always advances)
        k, back = j, 0
        while k > i + 1 and back + sizes[k - 1] <= overlap:
            back += sizes[k - 1]
            k -= 1
        i = max(k, i + 1)
    return chunks
