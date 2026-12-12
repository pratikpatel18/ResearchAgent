import pytest
from pydantic import BaseModel
from tenacity import wait_none

from schemas.llm_schema import DecomposeOutput
from services.llm_client import (
    BudgetExceeded,
    LLMClient,
    LLMFailure,
    PermanentLLMError,
    SchemaValidationFailed,
    TransientLLMError,
)
from tests.fakes import FakeLLM
from tests.unit.helpers import mk_settings


class ScriptBackend:
    """Returns / raises scripted items in order: (text, tokens_in, tokens_out) or an Exception."""

    def __init__(self, items):
        self.items, self.calls = list(items), []

    async def generate(self, model, prompt, system, temperature, json_schema):
        self.calls.append({"model": model, "prompt": prompt, "temperature": temperature, "schema": json_schema})
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def client(items, recorder=None, **kw):
    b = ScriptBackend(items)
    return LLMClient(mk_settings(), backend=b, recorder=recorder, retry_wait=wait_none(), **kw), b


async def test_429_retried_then_succeeds():
    c, b = client([TransientLLMError("429"), TransientLLMError("503"), ("hi", 10, 5)])
    r = await c.complete("p", purpose="decompose")
    assert r.text == "hi" and len(b.calls) == 3


async def test_transient_exhausted_raises_llm_failure_after_3_attempts():
    c, b = client([TransientLLMError("500")] * 3)
    with pytest.raises(LLMFailure):
        await c.complete("p", purpose="decompose")
    assert len(b.calls) == 3


async def test_400_not_retried():
    c, b = client([PermanentLLMError("400 bad request"), ("never", 1, 1)])
    with pytest.raises(LLMFailure):
        await c.complete("p", purpose="decompose")
    assert len(b.calls) == 1


async def test_invalid_json_triggers_one_repair_call():
    c, b = client([("not json", 10, 5), ('{"sub_queries": ["a b"]}', 10, 5)])
    out = await c.complete_json(DecomposeOutput, "p", purpose="decompose")
    assert out.sub_queries == ["a b"] and len(b.calls) == 2
    assert "did not match" in b.calls[1]["prompt"] and b.calls[1]["schema"] is not None


async def test_second_invalid_raises_typed_error_and_no_third_call():
    c, b = client([("bad", 1, 1), ("still bad", 1, 1), ('{"sub_queries": ["x y"]}', 1, 1)])
    with pytest.raises(SchemaValidationFailed):
        await c.complete_json(DecomposeOutput, "p", purpose="decompose")
    assert len(b.calls) == 2


async def test_code_fenced_json_accepted_without_repair():
    c, b = client([('```json\n{"sub_queries": ["a b"]}\n```', 1, 1)])
    assert (await c.complete_json(DecomposeOutput, "p", purpose="x")).sub_queries == ["a b"]
    assert len(b.calls) == 1


async def test_cost_accumulates_by_tier_and_ledger_rows_recorded():
    rows = []

    async def rec(row):
        rows.append(row)

    c, _ = client([("a", 1_000_000, 1_000_000), ("b", 1_000_000, 1_000_000)], recorder=rec, budget_usd=100)
    await c.complete("p", purpose="synthesize", tier="main")  # 1*1 + 1*2 = 3
    await c.complete("p", purpose="extract_claims", tier="fast")  # 0.5 + 1 = 1.5
    assert c.spent_usd == pytest.approx(4.5)
    assert [(r["purpose"], r["model"]) for r in rows] == [("synthesize", "main-m"), ("extract_claims", "fast-m")]
    assert rows[0]["cost_usd"] == pytest.approx(3.0)


async def test_budget_exceeded_raises_before_the_call():
    c, b = client([("a", 1_000_000, 0), ("never", 1, 1)], budget_usd=0.5)
    await c.complete("p", purpose="x")  # costs $1 -> over budget
    with pytest.raises(BudgetExceeded):
        await c.complete("p", purpose="x")
    assert len(b.calls) == 1  # backend NOT called the second time


async def test_failed_call_is_recorded_in_ledger():
    rows = []

    async def rec(row):
        rows.append(row)

    c, _ = client([PermanentLLMError("401")], recorder=rec)
    with pytest.raises(LLMFailure):
        await c.complete("p", purpose="decompose")
    assert rows[0]["success"] is False and "401" in rows[0]["error"]


async def test_temperature_sent_only_when_enabled():
    b = ScriptBackend([("a", 1, 1), ("b", 1, 1)])
    on = LLMClient(mk_settings(llm_send_temperature=True), backend=b, retry_wait=wait_none())
    off = LLMClient(mk_settings(llm_send_temperature=False), backend=b, retry_wait=wait_none())
    await on.complete("p", purpose="x", temperature=0)
    await off.complete("p", purpose="x", temperature=0)
    assert [c["temperature"] for c in b.calls] == [0, None]


# ---- FakeLLM keeps the same contract ----
async def test_fakellm_scripted_per_call_and_errors():
    fake = FakeLLM({"decompose": [{"sub_queries": ["a b"]}, RuntimeError("boom")]})
    assert (await fake.complete_json(DecomposeOutput, "p", purpose="decompose")).sub_queries == ["a b"]
    with pytest.raises(RuntimeError):
        await fake.complete_json(DecomposeOutput, "p", purpose="decompose")
    assert fake.count("decompose") == 2
    with pytest.raises(AssertionError):
        await fake.complete_json(BaseModel, "p", purpose="unscripted")


async def test_db_recorder_writes_ledger_row_and_run_total_matches(session):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from services import trace_service
    from services.llm_client import make_db_recorder

    rid = await trace_service.create_run(session, "ledger test query")
    sm = async_sessionmaker(session.bind, expire_on_commit=False)
    c, _ = client([("a", 1_000_000, 0), ("b", 0, 1_000_000)], recorder=make_db_recorder(sm, rid), budget_usd=100)
    await c.complete("p", purpose="decompose", tier="fast", temperature=0)
    await c.complete("p", purpose="synthesize")
    rows = (await session.execute(text(
        "SELECT purpose, model, temperature, cost_usd, success FROM llm_calls WHERE run_id=:r ORDER BY id"),
        {"r": rid})).all()
    assert [(r.purpose, r.model, r.success) for r in rows] == [("decompose", "fast-m", True), ("synthesize", "main-m", True)]
    assert float(rows[0].temperature) == 0.0
    assert sum(float(r.cost_usd) for r in rows) == pytest.approx(c.spent_usd)


def fb_client(items, **settings):
    b = ScriptBackend(items)
    s = mk_settings(llm_model_fallback="main-fb", llm_model_fast_fallback="fast-fb", **settings)
    return LLMClient(s, backend=b, retry_wait=wait_none()), b


async def test_overloaded_main_model_falls_back_and_records_the_answering_model():
    c, b = fb_client([TransientLLMError("503")] * 3 + [("ok", 10, 5)])
    r = await c.complete("p", purpose="judge_evidence")
    assert r.text == "ok" and r.model == "main-fb"
    assert [x["model"] for x in b.calls] == ["main-m"] * 3 + ["main-fb"]


async def test_fast_tier_uses_the_fast_fallback():
    c, b = fb_client([TransientLLMError("503")] * 3 + [("ok", 1, 1)])
    await c.complete("p", purpose="extract_claims", tier="fast")
    assert b.calls[-1]["model"] == "fast-fb"


async def test_fallback_also_failing_raises_llm_failure_and_permanent_errors_skip_fallback():
    c, b = fb_client([TransientLLMError("503")] * 6)
    with pytest.raises(LLMFailure):
        await c.complete("p", purpose="x")
    assert len(b.calls) == 6
    c2, b2 = fb_client([PermanentLLMError("400"), ("never", 1, 1)])
    with pytest.raises(LLMFailure):
        await c2.complete("p", purpose="x")
    assert len(b2.calls) == 1  # a bad request would fail on the fallback too


async def test_no_fallback_configured_keeps_three_attempts():
    c, b = client([TransientLLMError("503")] * 3)
    with pytest.raises(LLMFailure):
        await c.complete("p", purpose="x")
    assert len(b.calls) == 3


async def test_sdk_httpx2_timeout_is_transient_and_triggers_fallback():
    """Regression: google-genai raises httpx2.ReadTimeout, which used to escape as a crash."""
    import httpx2

    from services.llm_client import GeminiBackend

    class Boom:
        class aio:
            class models:
                @staticmethod
                async def generate_content(**kw):
                    raise httpx2.ReadTimeout("slow")

    g = GeminiBackend.__new__(GeminiBackend)
    g._client, g._types = Boom, __import__("google.genai.types", fromlist=["x"])
    with pytest.raises(TransientLLMError):
        await g.generate("m", "p", None, None, None)
    c, _ = fb_client([TransientLLMError("ReadTimeout")] * 3 + [("ok", 1, 1)])
    assert (await c.complete("p", purpose="x")).model == "main-fb"
