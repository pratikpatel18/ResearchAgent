import httpx
import pytest
import respx
from tenacity import wait_none

from tools.web_search import SERPAPI_URL, TAVILY_URL, SearchUnavailable, WebSearcher


def tavily_json(*items):
    return {"results": [{"title": t, "url": u, "content": c, "raw_content": raw, "score": 0.9}
                        for t, u, c, raw in items]}


GOOD = tavily_json(("Tech Daily", "https://techdaily.example/a?utm_source=x&id=1", "short", "FULL raw text"),
                   ("Other", "https://other.example/b", "content only", None))
SERP = {"organic_results": [{"title": "S", "link": "https://serp.example/x", "snippet": "snippet text"}]}


def searcher(serp=True):
    return WebSearcher("tvly-test", "serp-test" if serp else None, retry_wait=wait_none())


@respx.mock
async def test_tavily_success_prefers_raw_content_and_strips_tracking():
    route = respx.post(TAVILY_URL).respond(200, json=GOOD)
    out = await searcher().search("q", 8)
    assert out.provider == "tavily" and not out.fallback_used and not out.snippet_only
    assert [r.content for r in out.results] == ["FULL raw text", "content only"]
    assert out.results[0].url == "https://techdaily.example/a?id=1" and out.results[0].domain == "techdaily.example"
    assert route.calls[0].request.headers["authorization"] == "Bearer tvly-test"


@respx.mock
async def test_tavily_429_falls_back_to_serpapi_immediately():
    t = respx.post(TAVILY_URL).respond(429)
    respx.get(SERPAPI_URL).respond(200, json=SERP)
    out = await searcher().search("q")
    assert t.call_count == 1  # 429 is not retried
    assert out.provider == "serpapi" and out.fallback_used and out.snippet_only
    assert "snippet_only_sources" in out.warnings and "search_fallback_used" in out.warnings


@respx.mock
async def test_tavily_5xx_retried_up_to_3_times_then_fallback():
    t = respx.post(TAVILY_URL).respond(503)
    respx.get(SERPAPI_URL).respond(200, json=SERP)
    out = await searcher().search("q")
    assert t.call_count == 3 and out.provider == "serpapi"


@respx.mock
async def test_timeout_then_success_is_retried():
    route = respx.post(TAVILY_URL)
    route.side_effect = [httpx.ConnectTimeout("t"), httpx.Response(200, json=GOOD)]
    out = await searcher().search("q")
    assert route.call_count == 2 and out.provider == "tavily"


@respx.mock
async def test_both_fail_raises_typed_error():
    respx.post(TAVILY_URL).respond(401)
    respx.get(SERPAPI_URL).respond(500)
    with pytest.raises(SearchUnavailable):
        await searcher().search("q")


@respx.mock
async def test_no_fallback_configured_raises():
    respx.post(TAVILY_URL).respond(429)
    with pytest.raises(SearchUnavailable):
        await searcher(serp=False).search("q")


@respx.mock
async def test_unsafe_and_empty_results_filtered():
    respx.post(TAVILY_URL).respond(200, json=tavily_json(
        ("ok", "https://ok.example/a", "good text", None),
        ("ssrf", "http://169.254.169.254/latest", "secret", None),
        ("private", "http://10.0.0.5/x", "secret", None),
        ("file", "file:///etc/passwd", "secret", None),
        ("empty", "https://empty.example/", "   ", None)))
    out = await searcher().search("q")
    assert [r.url for r in out.results] == ["https://ok.example/a"]


@respx.mock
async def test_domain_filters_reapplied_client_side():
    respx.post(TAVILY_URL).respond(200, json=tavily_json(
        ("a", "https://a.example/1", "text a", None), ("b", "https://b.example/1", "text b", None)))
    s = searcher()
    assert [r.domain for r in (await s.search("q", include_domains=["a.example"])).results] == ["a.example"]
    assert [r.domain for r in (await s.search("q", exclude_domains=["a.example"])).results] == ["b.example"]


@respx.mock
async def test_max_results_enforced():
    respx.post(TAVILY_URL).respond(200, json=tavily_json(
        *[(f"t{i}", f"https://s{i}.example/", f"text {i}", None) for i in range(6)]))
    assert len((await searcher().search("q", max_results=3)).results) == 3
