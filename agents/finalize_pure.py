"""Choosing the final revision (pure)."""
from typing import Any


def pick_best(drafts: list[dict[str, Any]], critiques: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Best critiqued revision: no hard-gate failure first, then the higher score, then the later revision.
    A draft that was never critiqued (budget or timeout hit first) is used only when nothing else exists."""
    by_rev = {c["iteration"]: c for c in critiques}
    scored = [(d, by_rev[d["revision"]]) for d in drafts if d["revision"] in by_rev]
    if scored:
        return max(scored, key=lambda dc: (not dc[1]["hard_gate_failures"], dc[1]["overall_score"], dc[0]["revision"]))
    return (drafts[-1], None) if drafts else (None, None)
