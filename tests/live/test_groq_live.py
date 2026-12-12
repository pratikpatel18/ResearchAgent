"""The real Groq API (needs GROQ_API_KEY and a Groq model id in LLM_MODEL_FAST). No fakes."""
import asyncio

import pytest
from pydantic import BaseModel

from config import get_settings
from services.llm_client import LLMClient

pytestmark = pytest.mark.live


class Answer(BaseModel):
    capital: str
    country: str


def test_groq_returns_schema_valid_json_and_counts_tokens():
    s = get_settings()
    if not s.groq_api_key.get_secret_value():
        pytest.skip("needs GROQ_API_KEY in .env")
    s = s.model_copy(update={"llm_provider": "groq"})

    async def go():
        llm = LLMClient(s)
        out = await llm.complete_json(Answer, "What is the capital of France? Give the capital and the country.",
                                      purpose="decompose", tier="fast", temperature=0)
        return out, llm

    out, llm = asyncio.run(go())
    assert out.capital.lower() == "paris" and out.country.lower() == "france"
    assert llm.calls >= 1 and llm.tokens_in > 0 and llm.tokens_out > 0
