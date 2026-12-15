"""WebSearcher without inventing search results: real refused connections, real HTTP error statuses, and the
result filter run on the recorded demo run's real sources and passages (db/seed)."""
import json

import httpx
import pytest
from tenacity import wait_none

import tools.web_search as ws
from scripts.seed_demo_data import SEED
from tools.web_search import SearchUnavailable, WebResult, WebSearcher

DEAD = "http://127.0.0.1:9/"  # nothing listens on port 9: a real connection refusal


async def test_tavily_unreachable_without_serpapi_is_search_unavailable(monkeypatch):
    monkeypatch.setattr(ws, "TAVILY_URL", DEAD)
    with pytest.raises(SearchUnavailable, match="SerpAPI not configured"):
        await WebSearcher("k", retry_wait=wait_none()).search("notion pricing")


async def test_both_providers_unreachable_names_both_failures(monkeypatch):
    monkeypatch.setattr(ws, "TAVILY_URL", DEAD)
    monkeypatch.setattr(ws, "SERPAPI_URL", DEAD)
    with pytest.raises(SearchUnavailable, match=r"tavily failed \(ConnectError\); serpapi failed \(ConnectError\)"):
        await WebSearcher("k", "s", retry_wait=wait_none()).search("notion pricing")


@pytest.mark.parametrize(("status", "attempts"), [(500, 3), (503, 3), (401, 1), (429, 1)])
async def test_5xx_is_retried_three_times_and_4xx_falls_through_at_once(status, attempts):
    calls = []

    def answer(request):  # an error status only: no search content is made up
        calls.append(request.url.host)
        return httpx.Response(status)

    s = WebSearcher("k", client=httpx.AsyncClient(transport=httpx.MockTransport(answer)), retry_wait=wait_none())
    with pytest.raises(SearchUnavailable, match=f"HTTP {status}"):
        await s.search("q")
    assert calls == ["api.tavily.com"] * attempts


def real_results():
    t = json.loads(SEED.read_text(encoding="utf8"))["tables"]
    text_of: dict[str, str] = {}
    for c in t["source_chunks"]:
        text_of[c["source_id"]] = text_of.get(c["source_id"], "") + c["text"]
    return [WebResult(s["title"], s["url"], text_of.get(s["id"], ""), "") for s in t["sources"] if s["origin"] == "web"]


def test_filter_on_real_sources_drops_unsafe_and_empty_strips_tracking_and_applies_domains():
    real = real_results()
    assert len(real) >= 5 and all(r.content for r in real)
    first = real[0]
    tracked = WebResult(first.title, first.url + "?utm_source=x&utm_medium=y", first.content, "")
    unsafe = WebResult(first.title, "http://127.0.0.1/admin", first.content, "")
    empty = WebResult(first.title, "https://example.org/empty", "   ", "")
    out = ws._filter([tracked, unsafe, empty, *real[1:]], [], [], 50)
    assert out[0].url == first.url and out[0].domain == "ideaproof.io"  # tracking stripped, domain set
    assert all(r.url != unsafe.url and r.content.strip() for r in out) and len(out) == len(real)
    only = ws._filter(real_results(), ["www.sentra.app"], [], 50)
    assert {r.domain for r in only} == {"sentra.app"}
    rest = ws._filter(real_results(), [], ["ideaproof.io"], 50)
    from_ideaproof = sum("ideaproof.io" in r.url for r in real)
    assert "ideaproof.io" not in {r.domain for r in rest} and len(rest) == len(real) - from_ideaproof >= 1
    assert len(ws._filter(real_results(), [], [], 2)) == 2
