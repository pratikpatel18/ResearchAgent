from typing import Literal

from pydantic import BaseModel, Field


class Evidence(BaseModel):
    chunk_ref: str
    stance: Literal["supports", "contradicts", "neutral"]
    extracted_value: str | None = None
    similarity: float = 0.0
    strength: float = Field(0.0, ge=0, le=1)


class Claim(BaseModel):
    claim_ref: str
    text: str
    subject: str
    value: str | None = None
    unit: str | None = None
    time_period: str | None = None
    status: Literal["verified", "low_confidence", "conflicting", "unsupported"]
    confidence: float = Field(ge=0, le=1)
    independent_source_count: int = Field(ge=0)
    evidence: list[Evidence] = []
    conflict_group_id: str | None = None
    rationale: str = ""
