"""Deterministic trust anchor: plain code, no LLM. Produces the raw findings behind hard gates HG1-HG7.

shortcut: HG1 treats bare 4-digit years as non-facts and exempts the standard "No verified information found"
limitation line; upgrade to a real NER/date parser if titles or notes start slipping facts through.
"""
import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from schemas.report_schema import CitedStatement, ConflictNote, Report, ReportSection
from services.embed_service import Embedder

_STATUS_RANK = {"conflicting": 0, "low_confidence": 1, "verified": 2}
_FACT = re.compile(r"\d+(?:[.,]\d+)*\s*%|[$€£₹]\s*\d|\b\d[\d,]*(?:\.\d+)?\b")
_YEAR = re.compile(r"^(19|20)\d{2}$")
_NUM = re.compile(r"(?<![A-Za-z\d])\d[\d,]*(?:\.\d+)?")
_EXEMPT_LIMITATION = re.compile(r"^no verified information found on .+\(retrieved \d{4}-\d{2}-\d{2}\)\.?$|^not legal advice\.?$", re.IGNORECASE)
WEAK_SUPPORT_COSINE = 0.45
LEAK_COSINE = 0.85


@dataclass
class CitationCheck:
    missing_ids: list[str] = field(default_factory=list)  # HG2
    uncited: list[dict[str, Any]] = field(default_factory=list)  # HG1 (free-text facts)
    weak_support: list[dict[str, Any]] = field(default_factory=list)  # feedback only
    numeric_mismatch: list[dict[str, Any]] = field(default_factory=list)  # feedback only
    foreign_citations: list[dict[str, Any]] = field(default_factory=list)  # HG6
    label_mismatches: list[dict[str, Any]] = field(default_factory=list)  # HG7
    unsupported_leaks: list[dict[str, Any]] = field(default_factory=list)  # HG5
    coverage: float = 1.0

    @property
    def ok(self) -> bool:
        return not (self.missing_ids or self.uncited or self.foreign_citations or self.label_mismatches
                    or self.unsupported_leaks)


def has_fact(text: str) -> bool:
    return any(not _YEAR.match(m.group().strip()) for m in _FACT.finditer(text))


def numbers(text: str) -> set[str]:
    return {m.group().replace(",", "").rstrip(".") for m in _NUM.finditer(text)}


def _statements(report: Report) -> list[tuple[str, int, CitedStatement]]:
    out: list[tuple[str, int, CitedStatement]] = []
    secs: list[ReportSection] = [report.executive_summary, *report.sections]
    for s in secs:
        out += [(s.key, i, st) for i, st in enumerate(s.statements)]
    for n, c in enumerate(report.confidence_notes.conflicts):
        out += [(f"conflict:{n}", i, st) for i, st in enumerate(c.positions)]
    out += [("low_confidence", i, st) for i, st in enumerate(report.confidence_notes.low_confidence)]
    return out


def _all_cited_ids(report: Report) -> set[str]:
    ids = {c for _, _, st in _statements(report) for c in st.citations}
    for s in [report.executive_summary, *report.sections]:
        for row in s.table or []:
            for cell in row.values():
                ids.update(cell.citations)
    return ids


def check_citations(
    report: Report, chunks: dict[str, str], claims: list[dict[str, Any]], embedder: Embedder | None = None,
    required_sections: list[tuple[str, str]] | None = None, sub_queries: list[str] | None = None,
) -> CitationCheck:
    """chunks: chunk_ref -> text. claims: dicts with claim_ref, status, text, allowed_citations, sub_query_index."""
    res = CitationCheck()
    by_ref = {c["claim_ref"]: c for c in claims}

    res.missing_ids = sorted(i for i in _all_cited_ids(report) if i not in chunks)  # HG2

    # HG1: facts in free text that cannot carry a citation
    def flag(where: str, txt: str) -> None:
        if has_fact(txt):
            res.uncited.append({"where": where, "text": txt})

    flag("title", report.title)
    for s in [report.executive_summary, *report.sections]:
        flag(f"{s.key}:title", s.title)
        for ri, row in enumerate(s.table or []):
            for col, cell in row.items():
                if not cell.citations:
                    flag(f"{s.key}:table[{ri}].{col}", cell.value)
    for n, c in enumerate(report.confidence_notes.conflicts):
        flag(f"conflict:{n}:topic", c.topic)
        flag(f"conflict:{n}:note", c.note)
    for i, lim in enumerate(report.confidence_notes.limitations):
        if not _EXEMPT_LIMITATION.match(lim.strip()):
            flag(f"limitations[{i}]", lim)

    unsupported = [c for c in claims if c["status"] == "unsupported"]
    u_vecs = embedder.embed([c["text"] for c in unsupported]) if (embedder and unsupported) else None
    ok_claims = [c for c in claims if c["status"] != "unsupported"]
    ok_vecs: dict[str, Any] = {}
    if embedder and u_vecs is not None and ok_claims:
        ok_vecs = dict(zip((c["claim_ref"] for c in ok_claims), embedder.embed([c["text"] for c in ok_claims]), strict=True))

    for key, idx, st in _statements(report):
        where = {"section": key, "idx": idx}
        # HG6: citations must come from the statement's own claims
        allowed: set[str] = set()
        unknown = [r for r in st.claim_refs if r not in by_ref]
        for r in st.claim_refs:
            allowed.update(by_ref.get(r, {}).get("allowed_citations", []))
        bad = [c for c in st.citations if c not in allowed]
        if bad or unknown:
            res.foreign_citations.append({**where, "citations": bad, "unknown_claim_refs": unknown})
        # HG7: label must equal the weakest claim status
        known = [by_ref[r]["status"] for r in st.claim_refs if r in by_ref and by_ref[r]["status"] != "unsupported"]
        if known:
            weakest = min(known, key=lambda s: _STATUS_RANK[s])
            if st.confidence_label != weakest:
                res.label_mismatches.append({**where, "label": st.confidence_label, "expected": weakest})
        # HG5: unsupported claim leaked, by reference or paraphrase
        leaked = [r for r in st.claim_refs if by_ref.get(r, {}).get("status") == "unsupported"]
        if u_vecs is not None:
            sv = embedder.embed([st.text])[0]  # type: ignore[union-attr]
            # a statement worded closer to its own cited claims than to the unsupported one is not a leak of it
            own = max((float(np.dot(sv, ok_vecs[r])) for r in st.claim_refs if r in ok_vecs), default=0.0)
            leaked += [c["claim_ref"] for c, v in zip(unsupported, u_vecs, strict=True)
                       if LEAK_COSINE <= (sim := float(np.dot(sv, v))) and sim > own and c["claim_ref"] not in leaked]
        if leaked:
            res.unsupported_leaks.append({**where, "claims": leaked})
        # feedback-only support tests against cited chunk text
        texts = [chunks[c] for c in st.citations if c in chunks]
        if texts:
            nums = numbers(st.text)
            if nums:
                have = set().union(*(numbers(t) for t in texts))
                if nums - have:
                    res.numeric_mismatch.append({**where, "numbers_missing": sorted(nums - have)})
            elif embedder:
                sims = embedder.embed(texts) @ embedder.embed([st.text])[0]
                if float(sims.max()) < WEAK_SUPPORT_COSINE:
                    res.weak_support.append({**where, "max_cosine": round(float(sims.max()), 3)})

    # HG3 lives in hard_gates() (needs claims + report.confidence_notes); coverage here
    if required_sections is not None or sub_queries:
        res.coverage = _coverage(report, claims, required_sections or [], sub_queries or [])
    return res


def _coverage(report: Report, claims: list[dict[str, Any]], required: list[tuple[str, str]],
              sub_queries: list[str]) -> float:
    present = {s.key for s in report.sections if s.statements}
    lims = " ".join(report.confidence_notes.limitations).lower()
    covered = sum(1 for key, title in required if key in present or title.lower() in lims)
    sq_idx = {c["claim_ref"]: c.get("sub_query_index") for c in claims}
    used = {sq_idx.get(r) for _, _, st in _statements(report) for r in st.claim_refs}
    covered += sum(1 for i, q in enumerate(sub_queries) if i in used or q.lower() in lims)
    total = len(required) + len(sub_queries)
    return covered / total if total else 1.0


def conflict_positions(c: ConflictNote) -> set[str]:
    return {r for st in c.positions for r in st.claim_refs}
