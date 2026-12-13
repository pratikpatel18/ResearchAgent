import numpy as np
import pytest

from agents.verification_pure import (
    Ext,
    cluster_extractions,
    compare_values,
    confidence,
    decide_status,
    independence_groups,
    normalise_period,
    normalise_value,
    numbers_agree,
    periods_compatible,
    pick_canonical,
    split_by_value,
    truly_disagree,
    value_in_passage,
)


# ---------- decide_status ----------
@pytest.mark.parametrize("n_ind,contra,n_sup,want", [
    (0, False, 0, "unsupported"), (3, True, 0, "unsupported"),  # nothing supports -> unsupported even if contradicted
    (2, True, 2, "conflicting"), (1, True, 1, "conflicting"),
    (2, False, 2, "verified"), (3, False, 3, "verified"),
    (1, False, 1, "low_confidence"), (1, False, 2, "low_confidence"),  # two supports but one independent group
])
def test_decide_status(n_ind, contra, n_sup, want):
    assert decide_status(n_ind, contra, n_sup, 2) == want


def test_decide_status_respects_min_independent():
    assert decide_status(1, False, 1, 1) == "verified" and decide_status(2, False, 2, 3) == "low_confidence"


# ---------- numbers_agree / compare_values ----------
@pytest.mark.parametrize("a,b,want", [
    ("15.0%", "15%", True), ("15%", "10%", False),
    ("$49/mo", "$588/yr", True), ("$59/month", "$708/year", True), ("$59/month", "$49/month", False),
    ("1,200", "1.2k", True), ("2.5M", "2500000", True),
    ("100", "102", True), ("100", "103", False), ("100", "98", True), ("100", "97", False),  # +-2% edges
    ("59 USD/month", "$708/yr", True), ("€49/mo", "€588/yr", True),
])
def test_numbers_agree(a, b, want):
    assert numbers_agree(a, b) is want


@pytest.mark.parametrize("a,b", [
    ("$49/mo", "€49/mo"), ("49 USD/month", "49 EUR/month"),  # currency differs
    ("15%", "15 percentage points"), ("15%", "15pp"),  # percent vs points
    ("15%", "$15"), ("3 users", "3 GB"), ("abc", "15%"), (None, "15%"), ("", ""),
])
def test_incomparable_is_not_a_conflict(a, b):
    assert compare_values(a, b) == "incomparable" and not numbers_agree(a, b)


def test_normalise_value_details():
    assert normalise_value("$708/yr").amount == pytest.approx(59) and normalise_value("$708/yr").currency == "USD"
    assert normalise_value("59 per month").kind == "money"  # billing basis implies a price
    assert normalise_value("$1,200 per quarter").amount == pytest.approx(400)
    assert normalise_value("10% across all plans").kind == "percent"
    assert normalise_value("up to 3 users").unit_word == "user"
    assert normalise_value("Q3 2025 was strong") is not None  # 2025 parsed; Q3 not mistaken for a number
    assert normalise_value("15pp").kind == "points" and normalise_value("15 percentage points").kind == "points"
    assert normalise_value("no digits here") is None


# ---------- periods ----------
@pytest.mark.parametrize("raw,want", [
    ("2026", "2026"), ("FY2026", "2026"), ("2025-Q3", "2025-Q3"), ("Q3 2025", "2025-Q3"), ("2025q3", "2025-Q3"),
    ("2026-02", "2026-02"), ("2026-02-15", "2026-02"), ("February 2026", "2026-02"), ("Mar 2026", "2026-03"),
    ("March 5, 2026", "2026-03"), ("sometime", None), (None, None), ("2026-13", None),
])
def test_normalise_period(raw, want):
    assert normalise_period(raw) == want


@pytest.mark.parametrize("a,b,want", [
    ("2025", "2026", False), ("2025-Q3", "2026", False), (None, "2026", True), ("2026", None, True),
    ("2026", "2026-02", True), ("2026-Q1", "2026-02", True), ("2026-Q1", "2026-Q2", False),
    ("2026-01", "2026-02", False), ("2026-02", "Feb 2026", True), ("garbage", "2026", True),
])
def test_periods_compatible(a, b, want):
    assert periods_compatible(a, b) is want


# ---------- confidence ----------
def test_confidence_bounds_cap_and_monotonic():
    assert confidence(2, 0.6, 0.925, "verified") == pytest.approx(0.689, abs=0.001)  # WALKTHROUGH K1
    assert confidence(1, 0.9, 0.9, "low_confidence") == pytest.approx(0.56, abs=0.001)  # K2
    assert confidence(1, 0.6, 0.9, "conflicting") == 0.4  # capped
    assert confidence(5, 1.0, 1.0, "verified") == 1.0 and confidence(0, 0.0, 0.0, "unsupported") == 0.0
    vals = [confidence(n, 0.6, 0.9, "verified") for n in range(5)]
    assert vals == sorted(vals) and vals[3] == vals[4]  # increases with independent sources, saturating at 3


# ---------- independence ----------
LOOKUP = {
    "S1": {"publisher_group": "techdaily.example"}, "S2": {"publisher_group": "saasweekly.example"},
    "S3": {"publisher_group": "wire"}, "S7": {"publisher_group": "wire", "duplicate_of": "S3"},
    "S9": {"publisher_group": "other.example", "duplicate_of": "S1"},  # syndicated copy on a different domain
    "S10": {"publisher_group": "techdaily.example"},
}


def test_independence_groups():
    assert len(independence_groups(["S1", "S2"], LOOKUP)) == 2
    assert len(independence_groups(["S1", "S10"], LOOKUP)) == 1  # same domain counts once
    assert len(independence_groups(["S3", "S7"], LOOKUP)) == 1  # same publisher group + duplicate
    assert len(independence_groups(["S1", "S9"], LOOKUP)) == 1  # duplicate_of collapses across domains
    assert independence_groups(["S7"], LOOKUP) == {"wire"}  # copy resolves to the original's group
    assert independence_groups([], LOOKUP) == set()


# ---------- canonical claim / split ----------
def ext(text="Acme Pro costs $59/mo", value="59", unit="USD/month", ref="S1-C1", rel=0.6, rank=0, period="2026", **kw):
    return Ext(text, kw.get("subject", "Acme Pro"), "price", value, unit, period, ref, rel, rank, 0)


def test_same_fact_from_three_chunks_one_canonical_three_evidence_candidates():
    g = [ext(ref="S1-C1", rel=0.6, rank=2), ext(ref="S2-C1", rel=0.9, rank=1), ext(ref="S3-C1", rel=0.6, rank=0)]
    groups = split_by_value(g)
    assert len(groups) == 1 and len(groups[0]) == 3
    assert pick_canonical(groups[0]).chunk_ref == "S2-C1"  # most reliable wins


def test_canonical_ties_broken_by_specific_value_then_rank():
    a, b = ext(value="59", ref="A", rank=5), ext(value="59.00", ref="B", rank=9)
    assert pick_canonical([a, b]).chunk_ref == "B"  # more specific value
    assert pick_canonical([ext(ref="A", rank=5), ext(ref="B", rank=2)]).chunk_ref == "B"  # better rank


def test_disagreeing_values_split_into_one_group_each():
    g = [ext(value="15", unit="percent", ref="S5"), ext(value="10", unit="percent", ref="S6"),
         ext(value="15.0", unit="percent", ref="S7")]
    groups = split_by_value(g)
    assert [sorted(e.chunk_ref for e in x) for x in groups] == [["S5", "S7"], ["S6"]]


def test_billing_basis_and_missing_values_do_not_split():
    assert len(split_by_value([ext(value="59", unit="USD/month"), ext(value="708", unit="USD/year"),
                               ext(value=None, unit=None)])) == 1
    assert len(split_by_value([ext(value="49", unit="USD/month"), ext(value="49", unit="EUR/month")])) == 1


# ---------- clustering ----------
def vec(*xs):
    v = np.array(xs, dtype="float32")
    return v / np.linalg.norm(v)


def test_clustering_rules():
    same = vec(1, 0.1, 0)
    e1 = ext(period="2026"); e1.vec = same
    e2 = ext(period=None, ref="S2-C1"); e2.vec = same  # missing period: compatible
    e3 = ext(period="2025-Q3", ref="S4-C1"); e3.vec = same  # explicit different period -> own cluster
    e4 = ext(subject="Chartwell", ref="S5-C1"); e4.vec = same  # different subject
    e5 = ext(ref="S6-C1"); e5.vec = vec(0, 1, 0)  # similar subject but unrelated text (cosine 0)
    got = cluster_extractions([e1, e2, e3, e4, e5])
    assert [[e.chunk_ref for e in c] for c in got] == [["S1-C1", "S2-C1"], ["S4-C1"], ["S5-C1"], ["S6-C1"]]


# ---------- regressions from the live run: different tiers/rates are not conflicts ----------
def test_per_unit_rate_is_not_comparable_to_a_monthly_price():
    assert compare_values("$0.28 per 1,000 events", "$438/month") == "incomparable"
    assert compare_values("$0.28 per 1,000 events", "$0.30 per 1,000 events") == "disagree"
    assert compare_values("$15 per user per month", "$15/user/month") == "agree"


def test_tiers_and_billing_cadence_do_not_disagree():
    from agents.verification_pure import truly_disagree

    a = ext("Mixpanel Growth costs $438/month for 5M events billed yearly.", value="438", subject="Growth")
    b = ext("Mixpanel Growth costs $613/month for 5M events billed monthly.", value="613", subject="Growth")
    c = ext("Mixpanel Growth costs $1,635/month for 20M events.", value="1635", subject="Growth")
    d = ext("Mixpanel Growth costs $450/month for 5M events billed yearly.", value="450", subject="Growth")
    assert not truly_disagree(a, b) and not truly_disagree(a, c)  # cadence differs / volume differs
    assert truly_disagree(a, d)  # same tier and cadence, different price: a real conflict
    assert [len(g) for g in split_by_value([a, b, c])] == [1, 1, 1]


# ---------- regressions from the regulatory live run: paraphrased subjects/predicates must still cluster ----------
def test_predicate_families_group_date_like_predicates():
    from agents.verification_pure import predicate_family

    fam = {predicate_family(p) for p in ("compliance deadline", "application date", "effective date",
                                         "obligation effective date", "effective dates", "applies from")}
    assert fam == {"date"} and predicate_family("launch") == "launch" and predicate_family("price") == "price"


def test_subject_containment_but_not_unrelated_overlap():
    from agents.verification_pure import subjects_match

    assert subjects_match("Annex III systems", "EU AI Act Annex III high-risk systems")
    assert subjects_match("Acme Pro", "Acme Analytics Pro plan")
    assert not subjects_match("Annex I product-embedded systems", "Annex III systems")  # different annex
    assert not subjects_match("Acme Pro", "Chartwell list prices") and not subjects_match("Heap", "Mixpanel")


def test_paraphrased_annex_iii_date_claims_form_one_cluster_but_annex_i_stays_apart():
    same = vec(1, 0.2, 0)
    mk = lambda subj, pred, tp, ref: _e(subj, pred, tp, ref)

    def _e(subj, pred, tp, ref):
        e = Ext("x", subj, pred, tp, None, tp, ref, 0.6, 0, 0)
        e.vec = same
        return e

    exts = [mk("Annex III systems", "compliance deadline", "2027-12", "S1-C1"),
            mk("EU AI Act Annex III high-risk systems", "application date", "2027-12", "S2-C1"),
            mk("High-risk Annex III", "effective date", "2027-12", "S3-C1"),
            mk("Annex I product-embedded systems", "compliance deadline", "2028-08", "S4-C1")]
    assert [[e.chunk_ref for e in c] for c in cluster_extractions(exts)] == [["S1-C1", "S2-C1", "S3-C1"], ["S4-C1"]]


def test_is_outvoted_needs_a_clear_majority_and_a_single_dissenter():
    from agents.verification_pure import is_outvoted

    assert is_outvoted(4, 1) and is_outvoted(3, 1)
    assert not is_outvoted(2, 1) and not is_outvoted(4, 2) and not is_outvoted(4, 0) and not is_outvoted(1, 1)


def _ext(text_, value, unit="USD/seat/month", subject="Notion Plus plan"):
    return Ext(text=text_, subject=subject, predicate="price", value=value, unit=unit, period=None, chunk_ref="S1-C1")


def test_compound_and_cadence_silent_prices_do_not_conflict():
    """Regression (live run, Notion): '$12 monthly or $10 annual' and a silent '$10/seat/month' made false conflicts."""
    monthly = _ext("Notion Plus costs $12 billed monthly.", "12")
    annual = _ext("Plus costs $10 per member per month (billed annually).", "10")
    silent = _ext("Plus is $10/seat/month for small teams.", "10")
    both = _ext("Notion Plus costs $12 per member month to month or $10 per member per month on annual billing.", "12")
    both2 = _ext("Business costs $24 monthly or $20 per member per month billed yearly.", "24")
    assert not any(truly_disagree(monthly, o) for o in (annual, silent, both))
    assert not truly_disagree(both2, annual) and not truly_disagree(both, annual)
    assert both.compound and both2.compound and not monthly.compound
    same_cadence = _ext("Plus costs $11 billed annually.", "11")
    assert truly_disagree(annual, same_cadence)  # a genuine difference at the same cadence is still a conflict


def test_value_in_passage_guards_money_and_percent_support():
    """Regression (live run): 'Airtable top price is $54' was judged supported by a passage with no 54."""
    assert not value_in_passage("54 USD/user/month", "Team is $24 and Business is $45 per seat per month.")
    assert value_in_passage("54 USD/user/month", "Business: $54 per user per month, billed monthly.")
    assert value_in_passage("59 USD/month", "Pro is $708 a year when billed annually.")  # yearly form of the monthly price
    assert value_in_passage("15 percent", "Chartwell raised list prices by 15% in January.")
    assert not value_in_passage("15 percent", "Chartwell raised prices by 10%.")
    assert value_in_passage("0 USD/month", "The Free plan costs nothing.") and value_in_passage(None, "anything")
    assert value_in_passage("August 2, 2026", "The date is in the text somewhere else.")  # dates are not checked
    assert not value_in_passage("5000 blocks", "The Free plan now allows unlimited blocks for solo workspaces.")
    assert value_in_passage("5000 blocks", "Solo workspaces are capped at 5,000 blocks.")
    assert value_in_passage("2026", "no year here") and value_in_passage("19", "small bare numbers are unchecked")
