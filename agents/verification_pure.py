"""Pure verification logic (AGENTS.md section 4). No I/O, no LLM: unit-tested first."""
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

Cmp = Literal["agree", "disagree", "incomparable"]
Status = Literal["verified", "low_confidence", "conflicting", "unsupported"]
TOLERANCE = 0.02

# ---------------------------------------------------------------- values
_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR"}
_CODES = {"usd", "eur", "gbp", "inr"}
_NUM = re.compile(r"(?<![\w.])(-?\d[\d,]*(?:\.\d+)?)(?:\s?([kmb])(?![a-z]))?", re.IGNORECASE)
_MULT = {"k": 1e3, "m": 1e6, "b": 1e9}
_BASIS = (
    ("year", re.compile(r"/\s*(?:yr|year)\b|per\s+(?:year|annum)|\b(?:annual|annually|yearly|a year)\b", re.IGNORECASE)),
    ("quarter", re.compile(r"/\s*(?:qtr|quarter)\b|per\s+quarter|\bquarterly\b", re.IGNORECASE)),
    ("month", re.compile(r"/\s*(?:mo|month)\b|per\s+month|\bmonthly\b|a month", re.IGNORECASE)),
)
_TO_MONTH = {"month": 1.0, "quarter": 3.0, "year": 12.0}
_PERIOD_WORDS = {"mo", "month", "yr", "year", "qtr", "quarter", "annum"}
_PER = re.compile(r"(?:\bper\b|/)\s*(?:[\d,]+\s*)?([a-z]+)", re.IGNORECASE)
_POINTS = re.compile(r"percentage\s+points?|(?<![a-z])pp\b|(?<![a-z])pts\b", re.IGNORECASE)


@dataclass(frozen=True)
class NormValue:
    amount: float  # money with a known billing basis is converted to per month
    kind: Literal["money", "percent", "points", "count"]
    currency: str | None = None
    unit_word: str | None = None  # only for kind == "count"
    per: str | None = None  # "$0.28 per 1,000 events": a rate per something other than a billing period


def normalise_value(text: str | None) -> NormValue | None:
    """'$708/yr' -> 59 USD per month; '15.0%' -> 15 percent; '2.5k' -> 2500. None if no number."""
    if not text:
        return None
    m = _NUM.search(text)
    if not m:
        return None
    amount = float(m.group(1).replace(",", "")) * (_MULT[m.group(2).lower()] if m.group(2) else 1.0)
    low = text.lower()
    if _POINTS.search(text):
        return NormValue(amount, "points")
    if "%" in text or re.search(r"\bpercent\b", low):
        return NormValue(amount, "percent")
    cur = next((c for s, c in _SYMBOLS.items() if s in text), None) or next(
        (c.upper() for c in _CODES if re.search(rf"\b{c}\b", low)), None)
    basis = next((b for b, rx in _BASIS if rx.search(text)), None)
    if cur or basis:
        per = next((w.lower().rstrip("s") for w in _PER.findall(text) if w.lower() not in _PERIOD_WORDS), None)
        return NormValue(amount / _TO_MONTH[basis] if basis else amount, "money", cur, per=per)
    word = re.search(r"[a-z]+", low[m.end():])
    return NormValue(amount, "count", None, word.group().rstrip("s") if word else None)


def compare_values(a: str | None, b: str | None, tol: float = TOLERANCE) -> Cmp:
    x, y = normalise_value(a), normalise_value(b)
    if not x or not y or x.kind != y.kind:
        return "incomparable"
    if x.kind == "money" and x.currency and y.currency and x.currency != y.currency:
        return "incomparable"  # USD vs EUR is never a conflict
    if x.kind == "count" and x.unit_word and y.unit_word and x.unit_word != y.unit_word:
        return "incomparable"
    if x.per != y.per:
        return "incomparable"  # a per-1,000-events rate is not a monthly price
    top = max(abs(x.amount), abs(y.amount))
    return "agree" if top == 0 or abs(x.amount - y.amount) / top <= tol else "disagree"


def value_in_passage(valstr: str | None, passage: str) -> bool:
    """Guard against judge mistakes: a money/percent/count claim is only supported by a passage that contains its
    number (or the yearly/quarterly form of a monthly price). Counts are checked only with a unit word ("5000 blocks")
    or an amount >= 100, and never for years, so dates and small ordinals stay unchecked.
    shortcut: a number written in words ("fifteen dollars") or computed by the passage's reader is not found."""
    n = normalise_value(valstr)
    if not n or n.amount == 0:
        return True
    if n.kind == "count" and not ((n.unit_word or n.amount >= 100) and not 1900 <= n.amount <= 2100):
        return True
    targets = (n.amount, n.amount * 12, n.amount * 3) if n.kind == "money" else (n.amount,)
    for raw in _QNUM.findall(passage):
        m = normalise_value(raw)
        if m and any(abs(m.amount - x) / max(abs(x), 1e-9) <= TOLERANCE for x in targets):
            return True
    return False


def numbers_agree(a: str | None, b: str | None, tol: float = TOLERANCE) -> bool:
    return compare_values(a, b, tol) == "agree"


# ---------------------------------------------------------------- periods
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _parse_period(p: str | None) -> tuple[int, int | None, int | None] | None:
    """-> (year, quarter, month); finer fields None when the period is coarser."""
    if not p:
        return None
    s = p.strip().lower()
    if m := re.fullmatch(r"(?:fy\s?)?(\d{4})", s):
        return int(m[1]), None, None
    if m := re.fullmatch(r"(\d{4})[\s\-/]?q([1-4])", s):
        return int(m[1]), int(m[2]), None
    if m := re.fullmatch(r"q([1-4])[\s\-/]?(\d{4})", s):
        return int(m[2]), int(m[1]), None
    if (m := re.fullmatch(r"(\d{4})-(\d{1,2})(?:-\d{1,2})?", s)) and 1 <= int(m[2]) <= 12:
        return int(m[1]), (int(m[2]) - 1) // 3 + 1, int(m[2])
    if (m := re.fullmatch(r"([a-z]{3,9})\.?\s+(?:\d{1,2},?\s+)?(\d{4})", s)) and m[1][:3] in _MONTHS:
        mo = _MONTHS[m[1][:3]]
        return int(m[2]), (mo - 1) // 3 + 1, mo
    return None


def normalise_period(p: str | None) -> str | None:
    """'March 2026' -> '2026-03'; 'Q3 2025' -> '2025-Q3'; '2026' -> '2026'; unparseable -> None."""
    t = _parse_period(p)
    if not t:
        return None
    y, q, mo = t
    return f"{y}-{mo:02d}" if mo else f"{y}-Q{q}" if q else str(y)


def periods_compatible(a: str | None, b: str | None) -> bool:
    """Different explicit periods are a change over time, not a conflict. Missing/unparseable = compatible."""
    pa, pb = _parse_period(a), _parse_period(b)
    if not pa or not pb:
        return True
    if pa[0] != pb[0]:
        return False
    if pa[2] and pb[2]:
        return pa[2] == pb[2]
    if pa[1] and pb[1]:
        return pa[1] == pb[1]
    return True


# ---------------------------------------------------------------- extractions, clusters, canonical claims
_FAMILIES = {"price": "price", "pricing": "price", "cost": "price", "costs": "price", "fee": "price",
             "price_change": "price_change", "price_increase": "price_change", "price_decrease": "price_change",
             "pricing_change": "price_change"}


_WHEN = {"date", "dates", "deadline", "effective", "application", "apply", "applies", "compliance", "enforcement",
         "start", "starts", "applicable", "comply"}
_GENERIC = {"the", "a", "an", "of", "in", "for", "and", "to", "under", "by", "eu", "act", "ai", "system", "systems",
            "plan", "plans", "product", "products"}


def predicate_family(p: str) -> str:
    """'compliance deadline', 'application date' and 'effective date' are all the same kind of fact."""
    k = re.sub(r"[^a-z0-9]+", "_", p.lower()).strip("_")
    if k in _FAMILIES:
        return _FAMILIES[k]
    return "date" if set(k.split("_")) & _WHEN else k


def norm_subject(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", s.lower()).strip()


def subjects_match(a: str, b: str) -> bool:
    """Equal, or one subject's content words are contained in the other's ("Annex III systems" in
    "EU AI Act Annex III high-risk systems"). shortcut: word overlap, no entity resolution; upgrade if two
    different things ever share all their content words."""
    ta = {w for w in re.findall(r"[a-z0-9]+", a.lower()) if w not in _GENERIC}
    tb = {w for w in re.findall(r"[a-z0-9]+", b.lower()) if w not in _GENERIC}
    if not ta or not tb:
        return norm_subject(a) == norm_subject(b)
    return ta <= tb or tb <= ta


_QNUM = re.compile(r"\$?\d[\d,]*(?:\.\d+)?\s?[kmb]?(?![a-z0-9])", re.IGNORECASE)
_MONTH_TO_MONTH = re.compile(r"month[\s-]to[\s-]month", re.IGNORECASE)
_MONEY = re.compile(r"[$€£₹]\s?\d[\d,]*(?:\.\d+)?")
_CADENCE = re.compile(r"\b(yearly|annual|annually|monthly|quarterly)\b")


@dataclass
class Ext:
    """One extracted claim plus what the later steps need."""

    text: str
    subject: str
    predicate: str
    value: str | None
    unit: str | None
    period: str | None  # normalised
    chunk_ref: str
    reliability: float = 0.4
    rank: int = 0
    sub_query_index: int = 0
    vec: Any = field(default=None, repr=False)

    @property
    def qual(self) -> frozenset[Any]:
        """Qualifiers that make two prices different facts: other quantities in the text (5M events vs 20M events)
        and billing cadence (yearly vs monthly). Equal values with unequal qualifiers are not a conflict."""
        own = {n.amount for n in [normalise_value(self.value)] if n}
        nums = set()
        for raw in _QNUM.findall(self.text):
            n = normalise_value(raw)
            if n and n.amount not in own and not 1900 <= n.amount <= 2100:
                nums.add(n.amount)
        return frozenset(nums | self.cad)

    @property
    def cad(self) -> frozenset[str]:
        return frozenset("year" if w[0] in "ay" else w.removesuffix("ly") for w in _CADENCE.findall(self.text.lower()))

    @property
    def compound(self) -> bool:
        """One text carrying two prices or two billing cadences ("$12 monthly or $10 yearly"): which qualifier
        belongs to which price is unknowable, so it never disagrees with anything."""
        return (len(self.cad) > 1 or bool(_MONTH_TO_MONTH.search(self.text))
                or len({a for r in _MONEY.findall(self.text) if (n := normalise_value(r)) and (a := n.amount)}) > 1)

    @property
    def valstr(self) -> str | None:
        return f"{self.value} {self.unit or ''}".strip() if self.value else None


def quals_compatible(a: Ext, b: Ext) -> bool:
    """A missing qualifier is unknown, not different: {} fits {5M}; {5M, year} does not fit {5M, month}.
    Prices are stricter: a cadence-silent price next to a "billed monthly" one is ambiguous (list prices are
    usually the annual rate), so cadences must match exactly. Compound texts are never compatible.
    shortcut: this can hide a real conflict between a silent and a cadence-explicit price; revisit with live data."""
    if a.compound or b.compound:
        return False
    if predicate_family(a.predicate) == "price" and a.cad != b.cad:
        return False
    return a.qual <= b.qual or b.qual <= a.qual


def split_by_value(group: list[Ext]) -> list[list[Ext]]:
    """One group per distinct comparable value; incomparable or missing values never force a split."""
    out: list[list[Ext]] = []
    for e in group:
        for g in out:
            if quals_compatible(g[0], e) and compare_values(g[0].valstr, e.valstr) != "disagree":
                g.append(e)
                break
        else:
            out.append([e])
    return out


def truly_disagree(a: Ext, b: Ext) -> bool:
    """Same subject, predicate family, compatible period and qualifiers, but different values."""
    return (subjects_match(a.subject, b.subject)
            and predicate_family(a.predicate) == predicate_family(b.predicate)
            and periods_compatible(a.period, b.period) and quals_compatible(a, b)
            and compare_values(a.valstr, b.valstr) == "disagree")


def pick_canonical(group: list[Ext]) -> Ext:
    """Most reliable source, then most specific value, then best chunk rank."""
    spec = lambda e: len((e.value or "").partition(".")[2]) + bool(e.unit) + bool(e.period)
    return min(group, key=lambda e: (-e.reliability, -spec(e), e.rank))


def cluster_extractions(exts: list[Ext], min_cosine: float = 0.80) -> list[list[Ext]]:
    """Same subject + predicate family + compatible periods + text cosine >= min_cosine."""
    clusters: list[list[Ext]] = []
    for e in exts:
        for c in clusters:
            h = c[0]
            if (subjects_match(h.subject, e.subject)
                    and predicate_family(h.predicate) == predicate_family(e.predicate)
                    and all(periods_compatible(m.period, e.period) for m in c)
                    and float(np.dot(h.vec, e.vec)) >= min_cosine):
                c.append(e)
                break
        else:
            clusters.append([e])
    return clusters


# ---------------------------------------------------------------- independence, status, confidence
def independence_groups(source_refs: Iterable[str], lookup: dict[str, dict[str, Any]]) -> set[str]:
    """Distinct publisher groups; a near-duplicate resolves to the group of the source it copies."""
    groups: set[str] = set()
    for ref in source_refs:
        seen = set()
        while lookup.get(ref, {}).get("duplicate_of") and ref not in seen:
            seen.add(ref)
            ref = lookup[ref]["duplicate_of"]
        groups.add(lookup.get(ref, {}).get("publisher_group") or ref)
    return groups


def decide_status(n_independent: int, has_contradiction: bool, n_supporting: int, min_ind: int) -> Status:
    if n_supporting == 0:
        return "unsupported"
    if has_contradiction:
        return "conflicting"
    if n_independent >= min_ind:
        return "verified"
    return "low_confidence"


MAJORITY_MIN = 3


def is_outvoted(n_independent_support: int, n_independent_contra: int) -> bool:
    """One dissenting source against a clear majority (>= 3 independent sources) is dissent, not a conflict."""
    return n_independent_contra == 1 and n_independent_support >= MAJORITY_MIN


def confidence(n_independent: int, mean_reliability: float, mean_entailment: float, status: str) -> float:
    base = 0.60 * min(n_independent, 3) / 3 + 0.25 * mean_reliability + 0.15 * mean_entailment
    return round(max(0.0, min(base, 0.40 if status == "conflicting" else 1.0)), 3)


def counts_as_contradiction(claim_value: str | None, stance: str, extracted_value: str | None, strength: float) -> bool:
    """Numeric: both values comparable AND disagree. Non-numeric: judge says contradicts with strength >= 0.6."""
    if stance != "contradicts":
        return False
    a, b = normalise_value(claim_value), normalise_value(extracted_value)
    if a and b:
        return compare_values(claim_value, extracted_value) == "disagree"
    return strength >= 0.6
