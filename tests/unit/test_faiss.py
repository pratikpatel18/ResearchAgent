import asyncio

import pytest

from config import Settings
from services.embed_service import Embedder
from tools.faiss_retriever import FaissRetriever, rank_by_similarity

TEXTS = [
    "Acme Analytics Pro plan costs 59 dollars per month",
    "Chartwell raised list prices in January",
    "Brightlytics launched a free tier for small teams",
    "The weather in Mumbai is humid during monsoon season",
]


@pytest.fixture
def emb():
    return Embedder(Settings(_env_file=None, gemini_api_key="x", tavily_api_key="x", postgres_password="x",
                             api_key="x", embedding_backend="hash"))


def make(emb, tmp_path):
    return FaissRetriever(emb, tmp_path / "faiss" / "internal.index")


def test_add_then_search_returns_nearest(emb, tmp_path):
    f = make(emb, tmp_path)
    assert f.add(TEXTS) == [0, 1, 2, 3]
    top_id, score = f.search("how much does the Acme Pro plan cost per month", k=2)[0]
    assert top_id == 0 and score > 0.3
    assert f.add(["another doc"]) == [4]  # ids continue


def test_similarity_floor_applied(emb, tmp_path):
    f = make(emb, tmp_path)
    f.add(TEXTS)
    assert f.search("quantum chromodynamics lattice gauge", k=4) == []
    assert len(f.search("quantum chromodynamics lattice gauge", k=4, min_score=-1.0)) == 4


def test_save_load_survives_restart_and_is_atomic(emb, tmp_path):
    f = make(emb, tmp_path)
    f.add(TEXTS)
    f.save()
    assert not list((tmp_path / "faiss").glob("*.tmp"))
    g = make(emb, tmp_path)
    assert g.load() and g.ntotal == 4
    assert g.search("Brightlytics free tier", k=1)[0][0] == 2
    assert not make(emb, tmp_path / "nope").load()


def test_db_count_mismatch_detected(emb, tmp_path):
    f = make(emb, tmp_path)
    f.add(TEXTS)
    assert f.is_consistent(4) and not f.is_consistent(3)


def test_rebuild_reassigns_ids_after_delete(emb, tmp_path):
    f = make(emb, tmp_path)
    f.add(TEXTS)
    assert f.rebuild(TEXTS[:1] + TEXTS[2:]) == [0, 1, 2] and f.ntotal == 3
    assert f.search("Brightlytics free tier", k=1)[0][0] == 1


def test_empty_index_search(emb, tmp_path):
    assert make(emb, tmp_path).search("anything") == []


def test_rank_by_similarity(emb):
    s = rank_by_similarity(emb, "Acme Pro plan price", TEXTS)
    assert s.index(max(s)) == 0 and rank_by_similarity(emb, "q", []) == []


async def test_concurrent_async_adds_are_serialised_and_persisted(emb, tmp_path):
    f = make(emb, tmp_path)
    ids = await asyncio.gather(*(f.aadd([t]) for t in TEXTS))
    assert sorted(i for x in ids for i in x) == [0, 1, 2, 3]  # no duplicate ids
    assert (await f.asearch("Chartwell raised prices", k=1))[0][0] in range(4)
    g = make(emb, tmp_path)
    assert g.load() and g.ntotal == 4
