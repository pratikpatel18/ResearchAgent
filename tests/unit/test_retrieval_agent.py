import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from agents.base import AgentError, Deps
from agents.retrieval_agent import Cand, RetrievalAgent, Src, clean_sub_queries, parse_date, pick_diverse
from config import get_settings
from services import trace_service as ts
from services.embed_service import Embedder
from services.llm_client import LLMFailure, SchemaValidationFailed
from tests.fakes import FakeLLM
from tests.unit.helpers import mk_settings
from tools.faiss_retriever import FaissRetriever
from tools.web_search import SearchOutcome, SearchUnavailable, WebResult

ACME = "Acme Analytics Pro plan now costs 59 dollars per month effective March 2026. " * 3
BRIGHT = "Brightlytics launches a free tier for teams of up to 3 users in February 2026. " * 3


def wr(url, content, domain=None, published=None):
    return WebResult("T " + url, url, content, domain or url.split("/")[2], published)


class FakeSearcher:
    def __init__(self, by_query=None, default=None):
        self.by_query, self.default, self.calls = by_query or {}, default, []

    async def search(self, q, n=8, include_domains=None, exclude_domains=None):
        self.calls.append(q)
        r = self.by_query.get(q, self.default)
        if isinstance(r, Exception):
            raise r
        return r if isinstance(r, SearchOutcome) else SearchOutcome(r or [], "tavily")


@pytest.fixture
async def sm():
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def build(sm, subs, searcher=None, faiss=None, **settings):
    llm = FakeLLM({"decompose": [{"sub_queries": subs}] if isinstance(subs, list) else [subs]})
    st = mk_settings(embedding_backend="hash", **settings)
    return RetrievalAgent(Deps(sm, llm, Embedder(st), st, searcher, faiss)), llm


async def run(agent, sm, query="Compare Acme and Brightlytics pricing", **state):
    async with sm() as s:
        rid = await ts.create_run(s, query)
    out = await agent.run({"run_id": str(rid), "query": query, "report_type": "competitor_brief", **state})
    return rid, out


async def count(sm, rid, table):
    async with sm() as s:
        return (await s.execute(text(f"SELECT count(*) FROM {table} WHERE run_id=:r"), {"r": rid})).scalar_one()


# ---------- pure helpers ----------
def test_clean_sub_queries_caps_dedupes_and_falls_back():
    assert clean_sub_queries(["A b c", "a B  c", "x y z", "q r s"], "orig", 2) == ["A b c", "x y z"]
    assert clean_sub_queries(["", "  ", "x"], "orig question", 3) == ["orig question"]


def test_parse_date_formats():
    assert parse_date("2026-01-05").year == 2026 and parse_date("2026-01-05T10:00:00Z").tzinfo
    assert parse_date("Thu, 01 Jan 2026 10:00:00 GMT").month == 1
    assert parse_date("garbage") is None and parse_date(None) is None


def test_pick_diverse_forces_second_domain():
    def c(d, s):
        return Cand(Src(d, "web", "t", d, d, None, "h"), 0, "x", 1, 0, 1, 0, score=s)

    pool = [c("a.com", 0.9), c("a.com", 0.8), c("a.com", 0.7), c("b.com", 0.1)]
    assert {x.src.domain for x in pick_diverse(pool, 3)} == {"a.com", "b.com"}
    assert len(pick_diverse(pool, 3)) == 3
    assert {x.src.domain for x in pick_diverse(pool[:3], 3)} == {"a.com"}  # nothing else available


# ---------- decomposition ----------
async def test_subqueries_capped_by_option_and_saved(sm):
    agent, llm = build(sm, [f"query number {i} here" for i in range(8)],
                       FakeSearcher(default=[wr("https://a.example/1", ACME), wr("https://b.example/1", BRIGHT)]))
    rid, out = await run(agent, sm, options={"max_subqueries": 3})
    assert len(out["sub_queries"]) == 3
    async with sm() as s:
        assert (await ts.get_run(s, rid))["sub_queries"] == out["sub_queries"]
    assert llm.calls[0]["tier"] == "fast" and "<question>" in llm.calls[0]["prompt"]


@pytest.mark.parametrize("script", [SchemaValidationFailed("junk"), {"sub_queries": ["", "  "]}])
async def test_junk_decomposition_falls_back_to_original_query(sm, script):
    agent, _ = build(sm, script, FakeSearcher(default=[wr("https://a.example/1", ACME), wr("https://b.example/1", BRIGHT)]))
    _, out = await run(agent, sm, query="Compare Acme and Brightlytics pricing")
    assert out["sub_queries"] == ["Compare Acme and Brightlytics pricing"]


async def test_llm_outage_still_fails_the_node(sm):
    agent, _ = build(sm, LLMFailure("503"), FakeSearcher())
    with pytest.raises(LLMFailure):
        await run(agent, sm)


# ---------- chunks, ids, dedupe ----------
async def test_chunk_ids_unique_stable_and_state_matches_db(sm):
    s = FakeSearcher(default=[wr("https://a.example/1", ACME), wr("https://b.example/2", BRIGHT)])
    a1, _ = build(sm, ["acme pricing", "brightlytics pricing"], s)
    a2, _ = build(sm, ["acme pricing", "brightlytics pricing"], s)
    rid1, o1 = await run(a1, sm)
    _, o2 = await run(a2, sm)
    refs = [c["chunk_ref"] for c in o1["chunks"]]
    assert len(refs) == len(set(refs)) and all(r.startswith("S") and "-C" in r for r in refs)
    assert refs == [c["chunk_ref"] for c in o2["chunks"]]  # stable across runs
    assert await count(sm, rid1, "source_chunks") == len(refs)
    assert await count(sm, rid1, "sources") == len({c["source_ref"] for c in o1["chunks"]})


async def test_same_url_from_two_subqueries_and_repeated_text_stored_once(sm):
    page = "Acme raised prices in March 2026 for the Pro plan. " + "Acme raised prices in March 2026 for the Pro plan. " * 1
    s = FakeSearcher(default=[wr("https://a.example/1", page), wr("https://b.example/1", BRIGHT)])
    agent, _ = build(sm, ["acme pricing", "acme plans"], s)
    rid, out = await run(agent, sm, options={})
    assert await count(sm, rid, "sources") == 2  # not 4: URL dedupe across sub-queries
    texts = [c["text"] for c in out["chunks"] if c["domain"] == "a.example"]
    assert len(texts) == len(set(texts))


async def test_identical_text_on_two_sources_marks_duplicate_of(sm):
    s = FakeSearcher(default=[wr("https://prwire.example/1", BRIGHT), wr("https://newsbeat.example/1", BRIGHT)])
    agent, _ = build(sm, ["brightlytics free tier"], s)
    rid, out = await run(agent, sm)
    by = {c["domain"]: c for c in out["chunks"]}
    assert by["prwire.example"]["duplicate_of"] is None and by["newsbeat.example"]["duplicate_of"] == "S1"
    async with sm() as ses:
        n = (await ses.execute(text("SELECT count(*) FROM sources WHERE run_id=:r AND duplicate_of IS NOT NULL"),
                               {"r": rid})).scalar_one()
    assert n == 1


# ---------- warnings and failures ----------
async def test_fewer_than_two_domains_warns(sm):
    agent, _ = build(sm, ["acme pricing"], FakeSearcher(default=[wr("https://only.example/1", ACME)]))
    _, out = await run(agent, sm)
    assert {"code": "low_source_diversity", "detail": ""} in out["warnings"]


async def test_two_domains_no_diversity_warning(sm):
    agent, _ = build(sm, ["acme pricing"], FakeSearcher(default=[wr("https://a.example/1", ACME), wr("https://b.example/1", BRIGHT)]))
    _, out = await run(agent, sm)
    assert out["warnings"] == []


async def test_search_down_with_faiss_hits_degrades_to_faiss_only_with_warning(sm, tmp_path):
    faiss, did = await make_internal_doc(sm, tmp_path)
    try:
        agent, _ = build(sm, ["Acme Pro dollars per month competitor notes"], FakeSearcher(default=SearchUnavailable("both down")), faiss)
        _, out = await run(agent, sm)
        assert {c["origin"] for c in out["chunks"]} == {"internal"}
        assert "web_search_unavailable" in [w["code"] for w in out["warnings"]]
    finally:
        await drop_doc(sm, did)


async def test_zero_chunks_raises_no_sources_found(sm):
    agent, _ = build(sm, ["acme pricing"], FakeSearcher(default=SearchUnavailable("down")))
    with pytest.raises(AgentError) as e:
        await run(agent, sm)
    assert e.value.code == "NO_SOURCES_FOUND"


async def test_fallback_provider_warnings_are_propagated(sm):
    out = SearchOutcome([wr("https://a.example/1", ACME), wr("https://b.example/1", BRIGHT)], "serpapi", True, True,
                        ["search_fallback_used", "snippet_only_sources"])
    agent, _ = build(sm, ["acme pricing"], FakeSearcher(default=out))
    _, res = await run(agent, sm)
    assert {"search_fallback_used", "snippet_only_sources"} <= {w["code"] for w in res["warnings"]}


async def test_option_flags_disable_web_and_internal(sm, tmp_path):
    faiss, did = await make_internal_doc(sm, tmp_path)
    try:
        searcher = FakeSearcher(default=[wr("https://a.example/1", ACME)])
        agent, _ = build(sm, ["Acme Pro dollars per month competitor notes"], searcher, faiss)
        _, out = await run(agent, sm, options={"use_web_search": False})
        assert searcher.calls == [] and {c["origin"] for c in out["chunks"]} == {"internal"}
        agent, _ = build(sm, ["Acme Pro dollars per month competitor notes"], searcher, faiss)
        _, out = await run(agent, sm, options={"use_internal_kb": False})
        assert {c["origin"] for c in out["chunks"]} == {"web"}
    finally:
        await drop_doc(sm, did)


# ---------- ranking ----------
async def test_recency_boost_prefers_dated_recent_chunk(sm):
    recent = (datetime.now(UTC) - timedelta(days=30)).date().isoformat()
    old = (datetime.now(UTC) - timedelta(days=900)).date().isoformat()
    s = FakeSearcher(default=[wr("https://old.example/1", ACME, published=old),
                              wr("https://new.example/1", ACME + " ", published=recent)])
    agent, _ = build(sm, ["Acme Pro dollars per month competitor notes"], s, top_k_per_subquery=1)
    _, out = await run(agent, sm)
    assert [c["domain"] for c in out["chunks"]] == ["new.example"]


async def test_top_k_per_subquery_respected(sm):
    long_page = " ".join(f"Sentence {i} about Acme pricing and plans in 2026." for i in range(400))
    s = FakeSearcher(default=[wr("https://a.example/1", long_page), wr("https://b.example/1", BRIGHT)])
    agent, _ = build(sm, ["acme pricing"], s, top_k_per_subquery=4)
    _, out = await run(agent, sm)
    assert len(out["chunks"]) == 4 and len({c["domain"] for c in out["chunks"]}) == 2


# ---------- internal documents ----------
async def make_internal_doc(sm, tmp_path):
    emb = Embedder(mk_settings(embedding_backend="hash"))
    faiss = FaissRetriever(emb, tmp_path / "i.index")
    body = "Acme Pro: 49 dollars per month as of Q3 2025 per internal competitor notes."
    ids = faiss.add([body])
    async with sm() as s:
        did = (await s.execute(text(
            "INSERT INTO documents (title, filename, content_hash, num_chunks) VALUES "
            "('Competitor notes 2025', 'n.txt', :h, 1) RETURNING id"), {"h": "h" + body[:8] + str(ids)})).scalar_one()
        await s.execute(text(
            "INSERT INTO source_chunks (document_id, chunk_index, text, token_count, faiss_id, char_start, char_end) "
            "VALUES (:d, 0, :t, 15, :f, 0, :e)"), {"d": did, "t": body, "f": ids[0], "e": len(body)})
        await s.commit()
    return faiss, did


async def drop_doc(sm, did):
    async with sm() as s:
        await s.execute(text("DELETE FROM documents WHERE id=:d"), {"d": did})
        await s.commit()


async def test_internal_chunk_copy_has_own_ref_and_survives_document_deletion(sm, tmp_path):
    faiss, did = await make_internal_doc(sm, tmp_path)
    try:
        agent, _ = build(sm, ["Acme Pro dollars per month competitor notes"], FakeSearcher(default=[wr("https://a.example/1", BRIGHT)]), faiss)
        rid, out = await run(agent, sm)
        (internal,) = [c for c in out["chunks"] if c["origin"] == "internal"]
        assert internal["chunk_ref"].startswith("S") and internal["url"] is None and internal["reliability"] == 0.9
        async with sm() as s:
            row = (await s.execute(text(
                "SELECT origin_chunk_id, run_id, faiss_id FROM source_chunks WHERE run_id=:r AND chunk_ref=:c"),
                {"r": rid, "c": internal["chunk_ref"]})).one()
        assert row.origin_chunk_id is not None and row.faiss_id is None
        await drop_doc(sm, did)  # delete the document and its persistent chunks
        async with sm() as s:
            row = (await s.execute(text("SELECT text, origin_chunk_id FROM source_chunks WHERE run_id=:r AND chunk_ref=:c"),
                                   {"r": rid, "c": internal["chunk_ref"]})).one()
        assert "Acme Pro" in row.text and row.origin_chunk_id is None  # copy kept, link cleared
    finally:
        await drop_doc(sm, did)


async def test_state_is_json_serialisable_and_owned_keys_only(sm):
    agent, _ = build(sm, ["acme pricing"], FakeSearcher(default=[wr("https://a.example/1", ACME), wr("https://b.example/1", BRIGHT)]))
    _, out = await run(agent, sm)
    assert set(out) == {"sub_queries", "chunks", "warnings", "step_counter"}
    json.dumps(out)


def test_pick_diverse_with_single_slot_keeps_the_top_chunk():
    def c(d, s):
        return Cand(Src(d, "web", "t", d, d, None, "h"), 0, "x", 1, 0, 1, 0, score=s)

    assert pick_diverse([c("a.com", 0.9), c("b.com", 0.8)], 1)[0].src.domain == "a.com"
