"""Pure statistics for the benchmark (docs/EVALUATION.md §3–4). No database, no network: unit-tested."""
import math
import random
from typing import Any

STATUSES = ("verified", "low_confidence", "conflicting")


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95 % Wilson score interval for k successes out of n, as fractions. (0, 0) when n is 0."""
    if n == 0:
        return 0.0, 0.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def allocate(available: dict[str, int], total: int, floor: int = 10) -> dict[str, int]:
    """How many claims to sample per status: at least `floor` from each status that has them (or all it has), the rest
    proportional to what remains, never more than available."""
    take = {s: min(floor, available.get(s, 0)) for s in STATUSES}
    left = total - sum(take.values())
    while left > 0:
        room = {s: available.get(s, 0) - take[s] for s in STATUSES if available.get(s, 0) > take[s]}
        if not room:
            break
        s = max(room, key=lambda x: (room[x], x))  # largest remaining pool first: proportional in effect
        take[s] += 1
        left -= 1
    return take


def sample(claims: list[dict[str, Any]], total: int = 50, seed: int = 17, floor: int = 10) -> list[dict[str, Any]]:
    """Stratified random sample with a fixed seed: the same claims come out every time for the same input."""
    by: dict[str, list[dict[str, Any]]] = {s: [] for s in STATUSES}
    for c in sorted(claims, key=lambda c: str(c["claim_id"])):  # stable order before shuffling
        if c["status"] in by:
            by[c["status"]].append(c)
    take = allocate({s: len(v) for s, v in by.items()}, total, floor)
    rng = random.Random(seed)
    return [c for s in STATUSES for c in rng.sample(by[s], take[s])]


def weighted_grounding(labels: dict[str, tuple[int, int]], population: dict[str, int]) -> float | None:
    """Headline grounding: each status's grounded share weighted by that status's share of all included claims.
    labels: status -> (grounded, labelled). population: status -> claims of that status in the benchmark runs."""
    used = {s: population[s] for s in STATUSES if population.get(s) and labels.get(s, (0, 0))[1]}
    total = sum(used.values())
    if not total:
        return None
    return sum(labels[s][0] / labels[s][1] * n / total for s, n in used.items())


def config_changes(frozen: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """Keys whose value differs between the frozen benchmark config and the current one (a resumed benchmark must
    run on the same code, prompts, models and thresholds)."""
    return sorted(k for k in set(frozen) | set(now) if frozen.get(k) != now.get(k))
