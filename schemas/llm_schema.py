"""Shapes returned by each LLM call. FakeLLM fixtures use exactly these."""
from typing import Literal

from pydantic import BaseModel, Field

from schemas.report_schema import ChangeItem, ConfidenceNotes, FeedbackItem, ReportSection


class DecomposeOutput(BaseModel):
    sub_queries: list[str] = Field(min_length=1)


class ExtractedClaim(BaseModel):
    text: str
    subject: str
    predicate: str
    value: str | None = None
    unit: str | None = None
    time_period: str | None = None
    chunk_ref: str


class ExtractionOutput(BaseModel):
    claims: list[ExtractedClaim] = []


class ChunkVerdict(BaseModel):
    chunk_ref: str
    stance: Literal["supports", "contradicts", "neutral"]
    extracted_value: str | None = None
    strength: float = Field(ge=0, le=1)


class ClaimJudgement(BaseModel):
    claim_ref: str
    rationale: str = Field(min_length=20)  # written before the verdicts
    verdicts: list[ChunkVerdict] = Field(min_length=1)


class JudgeOutput(BaseModel):
    judgements: list[ClaimJudgement]


class RubricOutput(BaseModel):
    rationale: str = Field(min_length=40)  # written before the scores
    scores: dict[
        Literal["factual_grounding", "completeness", "source_coverage", "confidence_calibration", "clarity"],
        float,
    ]
    feedback: list[FeedbackItem] = []


class SynthesisDraft(BaseModel):
    """What the writer LLM returns; the agent adds sources, timestamps, revision and query (not LLM facts)."""

    title: str = Field(min_length=5)
    executive_summary: ReportSection
    sections: list[ReportSection] = []
    confidence_notes: ConfidenceNotes
    changes_made: list[ChangeItem] = []
