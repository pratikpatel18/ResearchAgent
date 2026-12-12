"""The shared run state. Agents return only the keys they own; LangGraph merges them (lists with `drafts`,
`critiques` and `warnings` append, every other key is overwritten)."""
import operator
from typing import Annotated, Any, TypedDict


class ResearchState(TypedDict, total=False):
    # inputs
    run_id: str
    query: str
    report_type: str
    options: dict[str, Any]
    # retrieval / verification
    sub_queries: list[str]
    chunks: list[dict[str, Any]]
    claims: list[dict[str, Any]]
    # revision loop
    iteration: int
    max_iterations: int
    min_score_gain: float
    drafts: Annotated[list[dict[str, Any]], operator.add]
    critiques: Annotated[list[dict[str, Any]], operator.add]
    feedback: list[dict[str, Any]]
    passed: bool
    # control
    cancelled: bool
    budget_exceeded: bool
    error: dict[str, str]  # {"code", "message"}: the run stops and Finalize closes it
    warnings: Annotated[list[Any], operator.add]
    # final
    final_report: dict[str, Any] | None
    final_revision: int | None
    outcome: str
    step_counter: int
