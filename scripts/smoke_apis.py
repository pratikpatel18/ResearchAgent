"""Phase 0 smoke test: one raw call each to Gemini, Tavily and SerpAPI. Prints no secrets."""
from pathlib import Path

import httpx
from google import genai
from google.genai import types

env = dict(
    line.split("=", 1) for line in Path(".env").read_text().splitlines() if "=" in line and not line.startswith("#")
)


def check(name, fn):
    try:
        print(f"[ok]   {name}: {fn()}")
    except Exception as e:  # noqa: BLE001 - smoke script reports any failure
        print(f"[FAIL] {name}: {type(e).__name__}: {str(e)[:300]}")


client = genai.Client(api_key=env["GEMINI_API_KEY"])
for key in ("LLM_MODEL", "LLM_MODEL_FAST"):
    check(f"gemini {env[key]}", lambda m=env[key]: client.models.generate_content(
        model=m, contents="Reply with the single word: pong",
        config=types.GenerateContentConfig(temperature=0)).text.strip())

# structured output (decision D-015)
check("gemini structured output", lambda: client.models.generate_content(
    model=env["LLM_MODEL_FAST"], contents="List two colours.",
    config=types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema={"type": "object", "properties": {"colors": {"type": "array", "items": {"type": "string"}}}},
    )).text.strip())

check("tavily", lambda: len(httpx.post("https://api.tavily.com/search", timeout=20, json={
    "api_key": env["TAVILY_API_KEY"], "query": "SaaS analytics pricing 2026", "max_results": 3}).raise_for_status().json()["results"]))

check("serpapi", lambda: len(httpx.get("https://serpapi.com/search.json", timeout=20, params={
    "q": "SaaS analytics pricing 2026", "api_key": env["SERPAPI_API_KEY"], "num": 3}).raise_for_status().json().get("organic_results", [])))
