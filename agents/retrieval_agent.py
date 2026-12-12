"""Retrieval Agent (the researcher): decompose -> web + internal search -> chunk -> rank/trim -> persist."""
import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import numpy as np

from agents.base import AgentError, BaseAgent, Ctx
from schemas.llm_schema import DecomposeOutput
from services import trace_service as ts
from services.embed_service import token_counter
from services.llm_client import SchemaValidationFailed
from services.prompts import load_prompt, render
from services.reliability import reliability_score
from tools.chunker import chunk_text
from tools.text_clean import clean_page_text
from tools.url_safety import content_hash, publisher_group
from tools.web_search import SearchUnavailable

WEB_RESULTS, INTERNAL_K, PARALLEL = 8, 5, 4
NEAR_DUP_COSINE, RECENCY_BOOST, RECENCY_DAYS = 0.95, 0.10, 365
RECENCY_TYPES = {"competitor_brief", "regulatory_summary"}
MAX_SOURCE_CHARS = 20_000  # shortcut: very long pages are truncated, raise if tail content matters


@dataclass
class Src:
    key: str
    origin: str
    title: str
    url: str | None
    domain: str
    published_at: datetime | None
    content_hash: str
    document_id: uuid.UUID | None = None
    sub_query_index: int = 0


@dataclass
class Cand:
    src: Src
    chunk_index: int
    text: str
    token_count: int
    char_start: int
    char_end: int
    sub_query_index: int
    origin_chunk_id: uuid.UUID | None = None
    score: float = 0.0
    vec: np.ndarray | None = None
    chunk_ref: str = ""
    duplicate_of: str | None = None


@dataclass
class Found:
    web: Any = None
    internal: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        try:
            d = parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def clean_sub_queries(raw: list[str], fallback: str, cap: int) -> list[str]:
    seen: dict[str, str] = {}
    for q in raw:
        q = " ".join(q.split())
        if 3 <= len(q) <= 300:
            seen.setdefault(q.lower(), q)
    return list(seen.values())[:cap] or [fallback]


def pick_diverse(items: list[Cand], k: int) -> list[Cand]:
    """Top-k by score, but keep >= 2 distinct domains when the pool has them."""
    picked = items[:k]
    if k >= 2 and len({c.src.domain for c in picked}) < 2 and len({c.src.domain for c in items}) >= 2 and picked:
        extra = next(c for c in items if c.src.domain != picked[0].src.domain)
        picked = picked[:-1] + [extra] if len(picked) >= k else [*picked, extra]
    return picked


class RetrievalAgent(BaseAgent):
    name = "retrieval"
    owned_keys = frozenset({"sub_queries", "chunks", "warnings"})

    def __init__(self, deps: Any):
        super().__init__(deps)
        self.prompt_version, self._prompt = load_prompt("retrieval")

    async def _decompose(self, query: str, cap: int) -> list[str]:
        prompt = render(self._prompt, max_subqueries=cap, query=query)
        try:
            out = await self.deps.llm.complete_json(DecomposeOutput, prompt, purpose="decompose", tier="fast",
                                                    temperature=0)
        except SchemaValidationFailed:
            return [query]  # junk output: fall back to the original question (LLM outages still fail the node)
        return clean_sub_queries(out.sub_queries, query, cap)

    async def _search_one(self, i: int, q: str, opts: dict[str, Any], ctx: Ctx, sem: asyncio.Semaphore) -> Found:
        d, f = self.deps, Found()
        async with sem:
            if opts.get("use_web_search", True) and d.searcher:
                try:
                    f.web = await ctx.tool_call("web_search", {"q": q, "n": WEB_RESULTS}, d.searcher.search(
                        q, WEB_RESULTS, opts.get("include_domains"), opts.get("exclude_domains")))
                    f.warnings += f.web.warnings
                except SearchUnavailable as e:
                    f.warnings.append("web_search_unavailable")
                    await ctx.progress("web search unavailable", sub_query=i, error=str(e)[:200])
            if opts.get("use_internal_kb", True) and d.faiss and d.faiss.ntotal:
                hits = await ctx.tool_call("faiss_search", {"q": q, "k": INTERNAL_K}, d.faiss.asearch(q, INTERNAL_K))
                async with d.sessionmaker() as s:
                    rows = {r["faiss_id"]: r for r in await ts.fetch_internal_chunks(s, [h[0] for h in hits])}
                f.internal = [rows[fid] for fid, _ in hits if fid in rows]
        return f

    async def execute(self, state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        d, st = self.deps, self.deps.settings
        opts = state.get("options") or {}
        query = state["query"]
        sub_queries = await self._decompose(query, min(int(opts.get("max_subqueries", st.max_subqueries)), st.max_subqueries))
        async with d.sessionmaker() as s:
            await ts.set_sub_queries(s, ctx.run_id, sub_queries)
        await ctx.progress("decomposed", sub_queries=sub_queries)

        sem = asyncio.Semaphore(PARALLEL)
        found = await asyncio.gather(*(self._search_one(i, q, opts, ctx, sem) for i, q in enumerate(sub_queries)))
        warnings = list(dict.fromkeys(w for f in found for w in f.warnings))

        cands = await self._build_candidates(found)
        if not cands:
            raise AgentError("NO_SOURCES_FOUND", "no chunks from web search or the internal knowledge base")
        await self._score_and_trim(cands, sub_queries, state.get("report_type", "competitor_brief"))
        kept = self._assign_refs(self._trim(cands, sub_queries))
        self._mark_near_duplicates(kept)

        thin = [i for i in range(len(sub_queries)) if len({c.src.domain for c in kept if c.sub_query_index == i}) < 2]
        if thin:
            warnings.append("low_source_diversity")
            await ctx.progress("fewer than 2 domains", sub_queries=thin)
        chunks = await self._persist(ctx, kept)
        await ctx.progress("retrieved", chunks=len(chunks), sources=len({c["source_ref"] for c in chunks}))
        return {"sub_queries": sub_queries, "chunks": chunks,
                "warnings": [{"code": w, "detail": ""} for w in warnings]}

    async def _build_candidates(self, found: list[Found]) -> list[Cand]:
        st = self.deps.settings
        count = await asyncio.to_thread(token_counter, st.embedding_backend, st.embedding_model)  # first call loads the tokenizer
        sources: dict[str, Src] = {}
        cands: list[Cand] = []
        for i, f in enumerate(found):
            for r in (f.web.results if f.web else []):
                if r.url in sources:  # same URL from another sub-query: stored once
                    continue
                src = sources[r.url] = Src(r.url, "web", r.title or r.domain, r.url, r.domain,
                                           parse_date(r.published_at), content_hash(r.content), None, i)
                seen: set[str] = set()
                pieces = await asyncio.to_thread(chunk_text, clean_page_text(r.content)[:MAX_SOURCE_CHARS], count,
                                                 st.chunk_size_tokens, st.chunk_overlap_tokens)
                for p in pieces:
                    h = content_hash(p.text)
                    if h not in seen:  # exact duplicate inside one source is stored once
                        seen.add(h)
                        cands.append(Cand(src, p.index, p.text, p.token_count, p.char_start, p.char_end, i))
            for row in f.internal:
                key = f"doc:{row['document_id']}"
                src = sources.setdefault(key, Src(key, "internal", row["title"], None, "internal",
                                                  row["ingested_at"], row["doc_hash"], row["document_id"], i))
                if not any(c.origin_chunk_id == row["chunk_id"] for c in cands):
                    cands.append(Cand(src, row["chunk_index"], row["text"], row["token_count"],
                                      row["char_start"] or 0, row["char_end"] or len(row["text"]), i, row["chunk_id"]))
        return cands

    async def _score_and_trim(self, cands: list[Cand], sub_queries: list[str], report_type: str) -> None:
        emb = self.deps.embedder
        vecs, qv = await asyncio.gather(emb.aembed([c.text for c in cands]), emb.aembed(sub_queries))
        cutoff = datetime.now(UTC) - timedelta(days=RECENCY_DAYS)
        for c, v in zip(cands, vecs, strict=True):
            c.vec, c.score = v, float(v @ qv[c.sub_query_index])
            if report_type in RECENCY_TYPES and c.src.published_at and c.src.published_at >= cutoff:
                c.score += RECENCY_BOOST  # undated chunks are neither boosted nor penalised

    def _trim(self, cands: list[Cand], sub_queries: list[str]) -> list[Cand]:
        kept: list[Cand] = []
        for i in range(len(sub_queries)):
            pool = sorted((c for c in cands if c.sub_query_index == i), key=lambda c: -c.score)
            kept += pick_diverse(pool, self.deps.settings.top_k_per_subquery)
        return kept

    @staticmethod
    def _assign_refs(kept: list[Cand]) -> list[Cand]:
        """S# by first appearance, C# in document order within each source."""
        order: dict[str, int] = {}
        for c in kept:
            order.setdefault(c.src.key, len(order) + 1)
        per_src: dict[str, list[Cand]] = {}
        for c in kept:
            per_src.setdefault(c.src.key, []).append(c)
        for key, cs in per_src.items():
            for n, c in enumerate(sorted(cs, key=lambda c: c.chunk_index), 1):
                c.chunk_ref = f"S{order[key]}-C{n}"
        return kept

    @staticmethod
    def _mark_near_duplicates(kept: list[Cand]) -> None:
        for i, c in enumerate(kept):
            for j in range(i):
                o = kept[j]
                if o.src.key != c.src.key and o.vec is not None and c.vec is not None \
                        and float(o.vec @ c.vec) > NEAR_DUP_COSINE:
                    c.duplicate_of = o.chunk_ref.split("-")[0]
                    break

    async def _persist(self, ctx: Ctx, kept: list[Cand]) -> list[dict[str, Any]]:
        st = self.deps.settings
        ids: dict[str, uuid.UUID] = {}
        out: list[dict[str, Any]] = []
        async with self.deps.sessionmaker() as s:
            for rank, c in enumerate(kept):
                sref = c.chunk_ref.split("-")[0]
                if sref not in ids:
                    dup_src = ids.get(c.duplicate_of) if c.duplicate_of else None
                    pg = publisher_group(c.src.domain) if c.src.origin == "web" else "internal"
                    ids[sref] = await ts.insert_source(s, ctx.run_id, {
                        "source_ref": sref, "origin": c.src.origin, "document_id": c.src.document_id, "url": c.src.url,
                        "title": c.src.title, "domain": c.src.domain, "publisher_group": pg,
                        "published_at": c.src.published_at, "content_hash": c.src.content_hash,
                        "duplicate_of": dup_src, "reliability_score": reliability_score(c.src.domain, c.src.origin),
                        "sub_query_index": c.src.sub_query_index})
                cid = await ts.insert_chunk(s, ctx.run_id, {
                    "source_id": ids[sref], "chunk_ref": c.chunk_ref, "origin_chunk_id": c.origin_chunk_id,
                    "chunk_index": c.chunk_index, "text": c.text, "token_count": c.token_count,
                    "char_start": c.char_start, "char_end": c.char_end, "embedding_model": st.embedding_model,
                    "retrieval_score": c.score, "sub_query_index": c.sub_query_index})
                out.append({
                    "chunk_ref": c.chunk_ref, "source_ref": sref, "chunk_id": str(cid), "source_id": str(ids[sref]),
                    "text": c.text, "title": c.src.title, "url": c.src.url, "domain": c.src.domain,
                    "publisher_group": publisher_group(c.src.domain) if c.src.origin == "web" else "internal",
                    "origin": c.src.origin, "published_at": c.src.published_at.isoformat() if c.src.published_at else None,
                    "reliability": reliability_score(c.src.domain, c.src.origin), "sub_query_index": c.sub_query_index,
                    "rank": rank, "retrieval_score": c.score, "duplicate_of": c.duplicate_of})
            await s.commit()
        return out
