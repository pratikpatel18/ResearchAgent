"""Tavily (primary) + SerpAPI (fallback). Only module that talks to search providers."""
from dataclasses import dataclass, field
from typing import Any

import httpx
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from tools.url_safety import is_safe_url, registrable_domain, strip_tracking

TAVILY_URL = "https://api.tavily.com/search"
SERPAPI_URL = "https://serpapi.com/search.json"
TIMEOUT_S = 15


class SearchUnavailable(Exception):
    """Both providers failed (or the fallback is not configured)."""


class _Retryable(Exception):
    """5xx / timeout / connection error: retried before falling back."""


class _Immediate(Exception):
    """429 / auth error: fall back at once."""


@dataclass
class WebResult:
    title: str
    url: str
    content: str  # Tavily raw_content when present, else content/snippet
    domain: str
    published_at: str | None = None
    score: float | None = None


@dataclass
class SearchOutcome:
    results: list[WebResult]
    provider: str
    fallback_used: bool = False
    snippet_only: bool = False
    warnings: list[str] = field(default_factory=list)


class WebSearcher:
    def __init__(self, tavily_key: str, serpapi_key: str | None = None, *,
                 client: httpx.AsyncClient | None = None, retry_wait: Any = None):
        self._tavily, self._serp = tavily_key, serpapi_key
        self._client = client or httpx.AsyncClient(timeout=TIMEOUT_S)
        self._wait = retry_wait or wait_exponential_jitter(initial=1, max=8)

    async def _request(self, method: str, url: str, **kw: Any) -> dict[str, Any]:
        try:
            r = await self._client.request(method, url, timeout=TIMEOUT_S, **kw)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise _Retryable(type(e).__name__) from e
        if r.status_code >= 500:
            raise _Retryable(f"HTTP {r.status_code}")
        if r.status_code >= 400:
            raise _Immediate(f"HTTP {r.status_code}")
        return r.json()  # type: ignore[no-any-return]

    async def _with_retries(self, method: str, url: str, **kw: Any) -> dict[str, Any]:
        async for attempt in AsyncRetrying(stop=stop_after_attempt(3), wait=self._wait,
                                           retry=retry_if_exception_type(_Retryable), reraise=True):
            with attempt:
                return await self._request(method, url, **kw)
        raise AssertionError("unreachable")

    async def search(self, query: str, max_results: int = 8, include_domains: list[str] | None = None,
                     exclude_domains: list[str] | None = None) -> SearchOutcome:
        inc, exc = include_domains or [], exclude_domains or []
        try:
            data = await self._with_retries(
                "POST", TAVILY_URL, headers={"Authorization": f"Bearer {self._tavily}"},
                json={"query": query, "search_depth": "advanced", "max_results": max_results,
                      "include_raw_content": True, "include_domains": inc, "exclude_domains": exc})
            return SearchOutcome(_filter(_parse_tavily(data), inc, exc, max_results), "tavily")
        except (_Retryable, _Immediate) as first:
            if not self._serp:
                raise SearchUnavailable(f"tavily failed ({first}); SerpAPI not configured") from first
            tavily_err = str(first)
        try:
            data = await self._with_retries("GET", SERPAPI_URL, params={
                "engine": "google", "q": query, "num": max_results, "api_key": self._serp})
        except (_Retryable, _Immediate) as second:
            raise SearchUnavailable(f"tavily failed ({tavily_err}); serpapi failed ({second})") from second
        return SearchOutcome(_filter(_parse_serp(data), inc, exc, max_results), "serpapi", True, True,
                             ["search_fallback_used", "snippet_only_sources"])


def _parse_tavily(data: dict[str, Any]) -> list[WebResult]:
    return [WebResult(r.get("title") or "", r.get("url") or "", r.get("raw_content") or r.get("content") or "",
                      "", r.get("published_date"), r.get("score")) for r in data.get("results", [])]


def _parse_serp(data: dict[str, Any]) -> list[WebResult]:
    return [WebResult(r.get("title") or "", r.get("link") or "", r.get("snippet") or "", "", r.get("date"))
            for r in data.get("organic_results", [])]


def _filter(results: list[WebResult], inc: list[str], exc: list[str], limit: int) -> list[WebResult]:
    """Drop unsafe/empty results, strip tracking params, re-apply domain filters client-side."""
    out: list[WebResult] = []
    for r in results:
        if not r.url or not r.content.strip() or not is_safe_url(r.url):
            continue
        r.url = strip_tracking(r.url)
        r.domain = registrable_domain(r.url)
        if inc and r.domain not in {registrable_domain(d) for d in inc}:
            continue
        if exc and r.domain in {registrable_domain(d) for d in exc}:
            continue
        out.append(r)
    return out[:limit]
