"""FakeLLM: same interface as LLMClient, scripted per purpose. No network, no cost."""
from typing import Any

from pydantic import BaseModel


class FakeLLM:
    """script = {"critique": [item1, item2], ...}. Each item is a dict / JSON str / BaseModel (returned)
    or an Exception instance (raised). The last item repeats once the list is exhausted."""

    def __init__(self, script: dict[str, list[Any]] | None = None):
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.calls: list[dict[str, Any]] = []
        self._n: dict[str, int] = {}
        self.spent_usd = 0.0

    def _next(self, purpose: str) -> Any:
        items = self.script.get(purpose)
        if not items:
            raise AssertionError(f"FakeLLM: no script for purpose {purpose!r}")
        i = self._n.get(purpose, 0)
        self._n[purpose] = i + 1
        item = items[min(i, len(items) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    async def complete_json(self, schema: type[BaseModel], prompt: str, *, purpose: str, **kw: Any) -> Any:
        self.calls.append({"purpose": purpose, "prompt": prompt, **kw})
        item = self._next(purpose)
        if callable(item):  # responder: item(prompt) -> dict / JSON / model
            item = item(prompt)
        if isinstance(item, schema):
            return item
        if isinstance(item, str):
            return schema.model_validate_json(item)
        return schema.model_validate(item)

    async def complete(self, prompt: str, *, purpose: str, **kw: Any) -> Any:
        self.calls.append({"purpose": purpose, "prompt": prompt, **kw})
        return self._next(purpose)

    def count(self, purpose: str) -> int:
        return sum(1 for c in self.calls if c["purpose"] == purpose)


def golden_script() -> dict[str, list[Any]]:
    """FakeLLM script that replays WALKTHROUGH.md end to end (tests/fixtures/golden/)."""
    import json
    from pathlib import Path

    g = Path(__file__).parent / "fixtures" / "golden"
    load = lambda n: json.loads((g / n).read_text(encoding="utf8"))
    return {
        "decompose": [load("decompose_1.json")],
        "extract_claims": [load("extract_claims_1.json")],
        "judge_evidence": [load("judge_evidence_1.json"), load("judge_evidence_2.json")],
        "synthesize": [load("synthesize_1.json"), load("synthesize_2.json")],
        "critique": [load("critique_rubric_1.json"), load("critique_rubric_2.json")],
    }
