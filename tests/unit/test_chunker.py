import itertools

import pytest

from services.embed_service import approx_token_count
from tools.chunker import chunk_text

SENT = "Acme raised the Pro plan price in March and added a new tier for teams. "


def doc(n):
    return "".join(f"{SENT[:-2]} number {i}. " for i in range(n)).strip()


def test_size_and_offsets_and_overlap_respected():
    text = doc(120)
    chunks = chunk_text(text, approx_token_count, size=100, overlap=20)
    assert len(chunks) > 3
    for c in chunks:
        assert c.token_count <= 100
        assert text[c.char_start:c.char_end] == c.text  # offsets exact
        assert c.text.rstrip().endswith(".")  # sentence boundary
    for a, b in itertools.pairwise(chunks):
        assert b.char_start < a.char_end  # overlap
        assert b.char_start > a.char_start  # always advances
    assert chunks[0].char_start == 0 and chunks[-1].char_end == len(text)  # nothing lost


def test_overlap_not_larger_than_requested():
    text = doc(80)
    for a, b in itertools.pairwise(chunk_text(text, approx_token_count, size=100, overlap=20)):
        assert approx_token_count(text[b.char_start:a.char_end]) <= 20


def test_single_long_sentence_is_split_on_words():
    text = "word " * 600
    chunks = chunk_text(text, approx_token_count, size=250, overlap=40)
    assert len(chunks) >= 3 and all(c.token_count <= 250 for c in chunks)


def test_short_and_empty():
    assert chunk_text("", approx_token_count) == []
    c = chunk_text("Just one sentence.", approx_token_count)
    assert len(c) == 1 and c[0].text == "Just one sentence."


def test_bad_overlap_rejected():
    with pytest.raises(ValueError):
        chunk_text("x", approx_token_count, size=10, overlap=10)


def test_real_minilm_tokenizer_never_exceeds_256_wordpieces():
    try:
        from services.embed_service import token_counter

        count = token_counter("sentence_transformers", "sentence-transformers/all-MiniLM-L6-v2")
    except Exception as e:  # noqa: BLE001 - offline / hub unavailable
        pytest.skip(f"tokenizer unavailable: {e}")
    assert count("pricing " * 1000) > 900  # regression: counts must not be capped by tokenizer truncation
    text = " ".join(f"Supercalifragilistic{i}ness pricing restructuring announcement, effective immediately." for i in range(400))
    chunks = chunk_text(text, count, size=250, overlap=40)
    assert len(chunks) > 5 and 150 <= max(count(c.text) for c in chunks) <= 256  # packed, not one sentence each
