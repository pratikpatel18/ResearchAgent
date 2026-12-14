"""Pure synthesis logic: template planning and the deterministic clean-up of the writer's draft. No I/O, no LLM."""
import re
from typing import Any

from agents.verification_pure import normalise_value, predicate_family
from schemas.llm_schema import SynthesisDraft
from schemas.report_schema import CitedStatement, ConfidenceNotes, ConflictNote, ReportSection

RANK = {"conflicting": 0, "low_confidence": 1, "verified": 2}
MAX_SUMMARY_WORDS = 150


def entity_of(subject: str) -> str:
    """shortcut: the first word of the subject is the entity ("Acme Analytics Pro plan" -> "Acme"); upgrade to an
    extractor-provided entity field if two companies ever share a first word."""
    w = (subject.split() or [subject])[0]
    return re.sub(r"[’']s?$", "", w).strip(",.;:") or subject


def usable(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in claims if c["status"] != "unsupported"]


def _entities(claims: list[dict[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for c in claims:
        out.setdefault(entity_of(c["subject"]).lower(), entity_of(c["subject"]))
    return out


def numeric_pricing_entities(claims: list[dict[str, Any]]) -> set[str]:
    return {entity_of(c["subject"]).lower() for c in claims
            if predicate_family(c["predicate"]) in ("price", "price_change")
            and normalise_value(f"{c['value'] or ''} {c['unit'] or ''}")}


def plan_sections(templates: dict[str, Any], report_type: str, claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Template sections for this report_type with conditions evaluated and per-entity sections expanded."""
    ok = usable(claims)
    ents = _entities(ok)
    out: list[dict[str, Any]] = []
    for sec in templates[report_type]["sections"]:
        cond = sec.get("condition")
        if cond:
            name, _, n = cond.partition(":")
            n = int(n or 0)
            met = {"min_numeric_pricing_competitors": len(numeric_pricing_entities(ok)) >= n,
                   "claims_involve_min_entities": len(ents) >= n,
                   "sources_conflict_or_silent": any(c["status"] == "conflicting" for c in ok)}[name.strip()]
            if not met:
                continue
        if sec.get("repeat_per_entity"):
            prefix = sec["key"].rstrip(":")
            out += [{**sec, "key": f"{prefix}:{e}", "title": e} for e in ents.values()]
        else:
            out.append(sec)
    return out


def weakest(refs: list[str], by_ref: dict[str, dict[str, Any]]) -> str:
    return min((by_ref[r]["status"] for r in refs), key=RANK.__getitem__)


def _words(sts: list[CitedStatement]) -> int:
    return sum(len(s.text.split()) for s in sts)


def clean_statement(st: CitedStatement, by_ref: dict[str, dict[str, Any]]) -> CitedStatement | None:
    """Enforce HG5/HG6/HG7 by construction: known supported claims only, citations from their allowed set, weakest label."""
    refs = [r for r in dict.fromkeys(st.claim_refs) if r in by_ref and by_ref[r]["status"] != "unsupported"]
    if not refs:
        return None
    allowed = {c for r in refs for c in by_ref[r]["allowed_citations"]}
    cites = [c for c in dict.fromkeys(st.citations) if c in allowed]
    if not cites:
        return None
    return st.model_copy(update={"claim_refs": refs, "citations": cites, "confidence_label": weakest(refs, by_ref)})


def _clean_list(sts: list[CitedStatement], by_ref: dict[str, dict[str, Any]], fixes: list[str], where: str
                ) -> list[CitedStatement]:
    pairs = [(s, clean_statement(s, by_ref)) for s in sts]
    kept = [c for _, c in pairs if c]
    if len(kept) != len(sts):
        fixes.append(f"{where}: dropped {len(sts) - len(kept)} statement(s) with unknown, unsupported or uncitable claims")
    if n := sum(1 for s, c in pairs if c and c != s):
        fixes.append(f"{where}: corrected citations, claim refs or label on {n} statement(s)")
    return kept


def _position(c: dict[str, Any], prefix: str = "") -> CitedStatement:
    return CitedStatement(text=prefix + c["text"], citations=c["allowed_citations"][:3] or ["S0-C0"],
                          claim_refs=[c["claim_ref"]], confidence_label="conflicting")


def missing_conflict_notes(notes: list[ConflictNote], claims: list[dict[str, Any]]) -> list[ConflictNote]:
    """HG3 by construction: every conflicting claim appears in some ConflictNote with both sides."""
    shown = {r for n in notes for p in n.positions for r in p.claim_refs}
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in claims:
        if c["status"] == "conflicting" and c["claim_ref"] not in shown:
            groups.setdefault(c.get("conflict_group_id") or c["claim_ref"], []).append(c)
    out = []
    for members in groups.values():
        pos = [_position(c) for c in members]
        if len(pos) == 1:  # lone claim: the other side is the contradicting evidence
            c = members[0]
            other = next((e for e in c["evidence"] if e["stance"] == "contradicts"), None)
            val = f" ({other['extracted_value']})" if other and other.get("extracted_value") else ""
            pos.append(CitedStatement(
                text=f"Another source reports a different value{val} for this claim.",
                citations=[other["chunk_ref"]] if other else pos[0].citations, claim_refs=[c["claim_ref"]],
                confidence_label="conflicting"))
        out.append(ConflictNote(topic=f"Sources disagree: {members[0]['subject']}", positions=pos,
                                note="The sources report different values; none is preferred."))
    return out


def sanitize(draft: SynthesisDraft, claims: list[dict[str, Any]], sections: list[dict[str, Any]]
             ) -> tuple[SynthesisDraft, list[str]]:
    """Returns the cleaned draft and a list of human-readable fixes (surfaced as warnings)."""
    by_ref = {c["claim_ref"]: c for c in claims}
    fixes: list[str] = []
    plan = {s["key"]: s for s in sections}
    prefixes = {s["key"].split(":")[0] + ":" for s in sections if s.get("repeat_per_entity")}

    summary = _clean_list(draft.executive_summary.statements, by_ref, fixes, "executive_summary")
    while len(summary) > 1 and _words(summary) > MAX_SUMMARY_WORDS:
        summary.pop()
        fixes.append("executive_summary: trimmed to 150 words")

    limits = list(draft.confidence_notes.limitations)
    out_sections: list[ReportSection] = []
    for sec in draft.sections:
        if sec.key not in plan and not sec.key.startswith(tuple(prefixes)):  # the writer may name entities its own way
            fixes.append(f"{sec.key}: not in the template for this report type, removed")
            continue
        sts = _clean_list(sec.statements, by_ref, fixes, sec.key)
        if sts or sec.table:
            out_sections.append(sec.model_copy(update={"statements": sts}))
    have = {s.key.lower() for s in out_sections}
    for key, s in plan.items():
        # an entity section counts as present if the writer's key starts with ours ("acme" matches "acme analytics")
        present = key.lower() in have or (s.get("repeat_per_entity") and any(h.startswith(key.lower()) for h in have))
        if s.get("required") and not present:
            line = f"No verified information found on {s['title']}"
            if line not in limits:
                limits.append(line)

    cleaned_pos = [(n, _clean_list(n.positions, by_ref, fixes, "conflict")) for n in draft.confidence_notes.conflicts]
    conflicts = [ConflictNote(topic=n.topic, note=n.note, positions=p) for n, p in cleaned_pos if len(p) >= 2]
    extra = missing_conflict_notes(conflicts, usable(claims))
    if extra:
        fixes.append(f"added {len(extra)} conflict note(s) for conflicts the writer left out")
    low = _clean_list(draft.confidence_notes.low_confidence, by_ref, fixes, "low_confidence")

    cleaned = draft.model_copy(update={
        "executive_summary": draft.executive_summary.model_copy(update={"statements": summary}),
        "sections": out_sections,
        "confidence_notes": ConfidenceNotes(conflicts=conflicts + extra, low_confidence=low, limitations=limits)})
    return cleaned, fixes


def _st(s: dict[str, Any], indent: str = "", seen: set[str] | None = None) -> str:
    text = s["text"]
    if seen is not None:  # low_confidence and conflict positions often repeat a section's statement word for word
        if text in seen:
            text = "(same text as above)"
        else:
            seen.add(text)
    return (f"{indent}- {text} {{cite {','.join(s['citations'])}; claims {','.join(s['claim_refs'])}; "
            f"{s['confidence_label']}}}")


def compact_draft(d: dict[str, Any]) -> str:
    """The previous draft for a revision prompt, one line per statement instead of JSON: the same facts (text,
    citations, claim refs, labels, table cells, notes) in far fewer tokens, so a revision stays under Groq's free
    8,000 tokens-per-minute request size."""
    out, seen = [f"title: {d['title']}"], set[str]()
    for sec in [d["executive_summary"], *d["sections"]]:
        out.append(f"[{sec['key']}] {sec['title']}")
        out += [_st(s, "", seen) for s in sec.get("statements") or []]
        for row in sec.get("table") or []:
            out.append("| " + " | ".join(f"{k}: {c['value']} ({','.join(c.get('citations') or [])})" for k, c in row.items()))
    n = d["confidence_notes"]
    out.append("[confidence_notes]")
    for c in n.get("conflicts") or []:
        out.append(f"conflict: {c['topic']}" + (f" ({c['note']})" if c.get("note") else ""))
        out += [_st(s, "  ", seen) for s in c["positions"]]
    if n.get("low_confidence"):
        out.append("low_confidence:")
        out += [_st(s, "  ", seen) for s in n["low_confidence"]]
    out += [f"limitation: {x}" for x in n.get("limitations") or []]
    return "\n".join(out)
