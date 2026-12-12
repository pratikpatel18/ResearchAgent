"""Pure routing and selection rules (no I/O)."""
from collections.abc import Mapping
from typing import Any

STOP_FLAGS = ("cancelled", "budget_exceeded", "error")


def should_stop(state: Mapping[str, Any]) -> bool:
    return any(state.get(k) for k in STOP_FLAGS)


def route_after_critique(state: Mapping[str, Any]) -> str:
    if should_stop(state) or state.get("passed"):
        return "finalize"
    if int(state.get("iteration", 0)) >= int(state.get("max_iterations", 3)):
        return "finalize"  # cap reached: best effort
    s = [c["overall_score"] for c in state.get("critiques", [])]
    if len(s) >= 2 and s[-1] < s[-2] + float(state.get("min_score_gain", 0.01)):
        return "finalize"  # no progress: another revision is unlikely to help
    return "synthesis"
