import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

CITE_ID = re.compile(r"^S\d+-C\d+$")
CLAIM_ID = re.compile(r"^K\d+$")
Status = Literal["verified", "low_confidence", "conflicting"]
ReportType = Literal["competitor_brief", "sales_call_prep", "regulatory_summary"]


def _check_ids(ids: list[str], pattern: re.Pattern[str], what: str) -> list[str]:
    for i in ids:
        if not pattern.match(i):
            raise ValueError(f"bad {what} id: {i!r}")
    return ids


class CitedStatement(BaseModel):
    text: str = Field(min_length=10)
    citations: list[str] = Field(min_length=1)  # makes an uncited statement impossible
    claim_refs: list[str] = Field(min_length=1)
    confidence_label: Status  # must equal weakest status of claim_refs (HG7, checked in critique)

    @field_validator("citations")
    @classmethod
    def _cit(cls, v: list[str]) -> list[str]:
        return _check_ids(v, CITE_ID, "citation")

    @field_validator("claim_refs")
    @classmethod
    def _refs(cls, v: list[str]) -> list[str]:
        return _check_ids(v, CLAIM_ID, "claim")


class TableCell(BaseModel):
    value: str
    citations: list[str] = []

    @field_validator("citations")
    @classmethod
    def _cit(cls, v: list[str]) -> list[str]:
        return _check_ids(v, CITE_ID, "citation")


class ReportSection(BaseModel):
    key: str
    title: str
    statements: list[CitedStatement] = []
    table: list[dict[str, TableCell]] | None = None


class ConflictNote(BaseModel):
    topic: str
    positions: list[CitedStatement] = Field(min_length=2)  # always both sides
    note: str = ""


class ConfidenceNotes(BaseModel):
    conflicts: list[ConflictNote] = []
    low_confidence: list[CitedStatement] = []
    limitations: list[str] = []


class SourceEntry(BaseModel):
    source_ref: str
    title: str
    url: str | None = None
    domain: str
    origin: Literal["web", "internal"]
    published_at: str | None = None
    retrieved_at: str


class Report(BaseModel):
    title: str
    query: str
    report_type: ReportType
    executive_summary: ReportSection
    sections: list[ReportSection] = Field(min_length=1)
    confidence_notes: ConfidenceNotes
    sources: list[SourceEntry] = Field(min_length=1)
    generated_at: str
    revision: int = 1


class ChangeItem(BaseModel):
    feedback_idx: int
    action: Literal["addressed", "rejected"]
    reason: str = Field(min_length=10)


class SynthesisOutput(BaseModel):
    report: Report
    changes_made: list[ChangeItem] = []


class FeedbackItem(BaseModel):
    section_key: str
    issue: str
    severity: Literal["critical", "major", "minor"]
    instruction: str = Field(min_length=15)


class CritiqueResult(BaseModel):
    iteration: int
    scores: dict[str, float]
    overall_score: float = Field(ge=0, le=1)
    hard_gate_failures: list[str] = []
    passed: bool
    feedback: list[FeedbackItem] = []
    citation_check: dict = {}
