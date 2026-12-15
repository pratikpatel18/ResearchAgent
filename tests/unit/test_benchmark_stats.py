from collections import Counter

import pytest

from benchmarks.stats import allocate, config_changes, sample, weighted_grounding, wilson


def test_wilson_matches_the_documented_example_and_edges():
    lo, hi = wilson(45, 50)  # EVALUATION.md: 45/50 = 90 %, interval about 79–96 %
    assert round(lo * 100) == 79 and round(hi * 100) == 96
    assert wilson(0, 0) == (0.0, 0.0)
    assert wilson(0, 10)[0] == 0.0 and wilson(10, 10)[1] == 1.0
    assert wilson(10, 10)[0] < 1.0  # 10/10 is not proof of 100 %


def test_allocate_keeps_a_floor_per_status_and_never_exceeds_what_exists():
    assert allocate({"verified": 200, "low_confidence": 60, "conflicting": 30}, 50) == \
        {"verified": 30, "low_confidence": 10, "conflicting": 10}
    assert allocate({"verified": 100, "low_confidence": 4, "conflicting": 0}, 50) == \
        {"verified": 46, "low_confidence": 4, "conflicting": 0}
    assert sum(allocate({"verified": 5, "low_confidence": 5, "conflicting": 5}, 50).values()) == 15


def test_sample_is_stratified_reproducible_and_ignores_unsupported():
    claims = [{"claim_id": f"c{i:03d}", "status": s} for i, s in
              enumerate(["verified"] * 120 + ["low_confidence"] * 40 + ["conflicting"] * 15 + ["unsupported"] * 9)]
    a, b = sample(claims), sample(list(reversed(claims)))
    assert [c["claim_id"] for c in a] == [c["claim_id"] for c in b]  # same seed, same input set: same sample
    assert len(a) == 50 and len({c["claim_id"] for c in a}) == 50
    counts = Counter(c["status"] for c in a)
    assert counts["low_confidence"] >= 10 and counts["conflicting"] >= 10 and "unsupported" not in counts
    assert [c["claim_id"] for c in sample(claims, seed=18)] != [c["claim_id"] for c in a]


def test_weighted_grounding_weights_each_status_by_its_share_of_all_claims():
    labels = {"verified": (27, 30), "low_confidence": (6, 10), "conflicting": (5, 10)}
    population = {"verified": 300, "low_confidence": 60, "conflicting": 40}
    assert weighted_grounding(labels, population) == pytest.approx(0.9 * 0.75 + 0.6 * 0.15 + 0.5 * 0.10)
    assert weighted_grounding({}, population) is None
    assert weighted_grounding({"verified": (9, 10)}, {"verified": 50, "conflicting": 50}) == pytest.approx(0.9)


def test_config_changes_names_every_changed_key():
    frozen = {"commit": "a", "prompts": {"retrieval": "1.1"}, "llm_model": "x"}
    assert config_changes(frozen, dict(frozen)) == []
    assert config_changes(frozen, {**frozen, "prompts": {"retrieval": "1.2"}, "extra": 1}) == ["extra", "prompts"]
