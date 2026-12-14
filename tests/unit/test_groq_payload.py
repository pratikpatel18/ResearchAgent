"""Groq request building (pure) and the provider switch. The real Groq call is tested in tests/live."""
import pytest
from pydantic import ValidationError

from services.llm_client import (
    DailyCapError,
    GeminiBackend,
    GroqBackend,
    LLMFailure,
    TransientLLMError,
    fallback_model,
    groq_payload,
    is_daily_cap,
    is_retryable,
    make_backend,
    parse_model,
    salvaged_generation,
)
from tests.unit.helpers import mk_settings


def test_plain_request_has_no_system_message_or_response_format():
    b = groq_payload("m", "hello", None, None, None)
    assert b == {"model": "m", "messages": [{"role": "user", "content": "hello"}]}


def test_json_request_puts_the_schema_in_the_system_message_and_uses_json_mode():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    b = groq_payload("m", "p", "be brief", 0.0, schema)
    assert b["response_format"] == {"type": "json_object"} and b["temperature"] == 0.0
    sysm = b["messages"][0]["content"]
    assert sysm.startswith("be brief") and "JSON" in sysm and '"properties":{"a":{"type":"string"}}' in sysm
    assert b["messages"][1] == {"role": "user", "content": "p"}


def test_provider_switch():
    assert isinstance(make_backend(mk_settings(llm_provider="groq", groq_api_key="k")), GroqBackend)
    assert isinstance(make_backend(mk_settings(llm_provider="gemini")), GeminiBackend)
    with pytest.raises(LLMFailure):
        make_backend(mk_settings(llm_provider="groq"))  # no key


def test_gpt_oss_models_get_low_reasoning_effort_and_other_models_do_not():
    assert groq_payload("openai/gpt-oss-20b", "p", None, None, None)["reasoning_effort"] == "low"
    assert "reasoning_effort" not in groq_payload("qwen/qwen3.8-27b", "p", None, None, None)


# ---- TokenThrottle: pure scheduling logic with an injected clock (no LLM, no network)
async def test_throttle_books_immediately_under_the_limit_and_waits_for_the_window_when_over():
    from services.llm_client import TokenThrottle

    now = [0.0]
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    TokenThrottle._used.clear()
    th = TokenThrottle(1000, headroom=1.0, clock=lambda: now[0], sleep=sleep)
    a = await th.reserve("m", 600)
    await th.reserve("m", 300)
    assert slept == []                           # 900 <= 1000: no waiting
    th.settle(a, 100)                            # the real count replaces the estimate (600 -> 100)
    await th.reserve("m", 500)
    assert slept == []                           # 100 + 300 + 500 = 900
    await th.reserve("m", 400)                   # 1300 > 1000: must wait until the first booking leaves the window
    assert slept and 59.9 < now[0] < 60.5
    await th.reserve("other-model", 1000)        # models have separate budgets
    assert len(slept) == 1


async def test_throttle_lets_a_request_larger_than_the_whole_budget_through_on_an_empty_window():
    from services.llm_client import TokenThrottle

    TokenThrottle._used.clear()
    th = TokenThrottle(1000, headroom=1.0, clock=lambda: 0.0, sleep=lambda s: (_ for _ in ()).throw(AssertionError("slept")))  # type: ignore[arg-type,return-value]
    await th.reserve("m", 5000)  # can never fit: the provider decides


def test_token_estimate_counts_prompt_system_schema_and_a_longer_answer_for_json():
    from services.llm_client import estimate_tokens

    assert estimate_tokens("x" * 3500, None, None) == 1000 + 800
    assert estimate_tokens("x" * 3500, "y" * 350, {"a": 1}) > 1000 + 100 + 1500


def test_parse_model_unwraps_json_that_a_model_put_inside_strings():
    """Regression (live Groq run): gpt-oss returned judgements as ["{...}", "{...}"] and the run failed."""
    from pydantic import ValidationError

    from schemas.llm_schema import JudgeOutput
    from services.llm_client import parse_model

    obj = '{"claim_ref":"K1","rationale":"The passage states the same price clearly.","verdicts":[{"chunk_ref":"S1-C1","stance":"supports","extracted_value":"59","strength":0.9}]}'
    import json

    wrapped = json.dumps({"judgements": [obj, obj]})          # strings holding objects
    assert len(parse_model(JudgeOutput, wrapped).judgements) == 2
    assert len(parse_model(JudgeOutput, json.dumps({"judgements": [json.loads(obj)]})).judgements) == 1  # valid stays valid
    assert len(parse_model(JudgeOutput, "```json\n" + wrapped + "\n```").judgements) == 2           # fenced
    with pytest.raises(ValidationError):
        parse_model(JudgeOutput, json.dumps({"judgements": ["not json at all"]}))                    # still an error


def test_a_groq_json_validate_failed_400_hands_the_models_text_to_the_normal_parse_path():
    body = '{"error":{"message":"Failed to generate JSON.","type":"invalid_request_error","code":"json_validate_failed","failed_generation":" {\\"judgements\\": []} "}}'
    assert salvaged_generation(body) == '{"judgements": []}'
    empty = '{"error":{"code":"json_validate_failed","failed_generation":""}}'
    assert salvaged_generation(empty) is None  # nothing to salvage: stays a hard failure
    assert salvaged_generation('{"error":{"code":"rate_limit_exceeded"}}') is None and salvaged_generation("not json") is None


def _judgement(ref):
    return {"claim_ref": ref, "rationale": "The passage states the price and period of the claim directly.",
            "verdicts": [{"chunk_ref": "S1-C1", "stance": "supports", "strength": 0.9}]}


def test_parse_model_keeps_good_list_items_and_drops_loose_string_fragments_gpt_oss_emits():
    import json

    from schemas.llm_schema import JudgeOutput

    # shape seen live: one good object, then the next object's tokens as separate list items
    raw = json.dumps({"judgements": [_judgement("K4"), "claim_ref", ":", "K5", "rationale", ":"]})
    out = parse_model(JudgeOutput, raw)
    assert [j.claim_ref for j in out.judgements] == ["K4"]
    with pytest.raises(ValidationError):  # nothing usable left: still a failure
        parse_model(JudgeOutput, json.dumps({"judgements": ["claim_ref", ":", "K5"]}))
    bad_field = _judgement("K4") | {"rationale": "short"}  # a wrong field is not a loose fragment: not repaired here
    with pytest.raises(ValidationError):
        parse_model(JudgeOutput, json.dumps({"judgements": [bad_field, "x"]}))


def test_the_judge_never_falls_back_to_the_weaker_model_but_other_calls_may():
    from config import Settings

    s = Settings(_env_file=None, gemini_api_key="x", tavily_api_key="x", postgres_password="x", api_key="x",
                 llm_model_fallback="small-model", llm_model_fast_fallback="big-model")
    assert fallback_model(s, "main", "judge_evidence") == ""
    assert fallback_model(s, "main", "synthesize") == "small-model" and fallback_model(s, "fast", "extract_claims") == "big-model"


def test_a_daily_cap_429_is_not_retried_but_a_per_minute_429_is():
    tpd = '{"error":{"message":"Rate limit reached for model `m` on tokens per day (TPD): Limit 200000, Used 198488"}}'
    tpm = '{"error":{"message":"Rate limit reached for model `m` on tokens per minute (TPM): Limit 8000, Used 7426"}}'
    assert is_daily_cap(429, tpd) and not is_daily_cap(429, tpm) and not is_daily_cap(503, tpd)
    assert not is_retryable(DailyCapError("x")) and is_retryable(TransientLLMError("x"))
    assert isinstance(DailyCapError("x"), TransientLLMError)  # so a call with a fallback model still tries it


def test_parse_model_moves_top_level_fields_the_model_wrote_inside_a_list_back_out():
    import json

    from pydantic import BaseModel

    class Sec(BaseModel):
        key: str

    class Draft(BaseModel):
        title: str
        sections: list[Sec]
        confidence_notes: dict
        changes_made: list[str]

    # the shape gpt-oss-120b produced live on 2026-12-14 for SynthesisDraft
    raw = json.dumps({"title": "t", "sections": [{"key": "a"}, {"key": "b"}, "confidence_notes", ":",
                                                 {"conflicts": []}, "changes_made", ":", []]})
    d = parse_model(Draft, raw)
    assert [s.key for s in d.sections] == ["a", "b"] and d.confidence_notes == {"conflicts": []} and d.changes_made == []
    # a list item that only looks like a field name is left alone when the field is already present
    raw2 = json.dumps({"title": "t", "sections": [{"key": "a"}], "confidence_notes": {}, "changes_made": ["title", ":", "x"]})
    assert parse_model(Draft, raw2).changes_made == ["title", ":", "x"]
