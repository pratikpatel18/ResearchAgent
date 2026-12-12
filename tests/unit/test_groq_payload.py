"""Groq request building (pure) and the provider switch. The real Groq call is tested in tests/live."""
import pytest

from services.llm_client import GeminiBackend, GroqBackend, LLMFailure, groq_payload, make_backend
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
