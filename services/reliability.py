"""Source-reliability prior from config/reliability.yaml (AGENTS.md section 4). A heuristic, not a measurement."""
from functools import lru_cache
from pathlib import Path

import yaml

_PATH = Path(__file__).resolve().parents[1] / "config" / "reliability.yaml"


@lru_cache
def _cfg() -> dict:
    return yaml.safe_load(_PATH.read_text(encoding="utf8"))  # type: ignore[no-any-return]


def reliability_score(domain: str, origin: str) -> float:
    c = _cfg()
    if origin == "internal":
        return float(c["internal"])
    domain = (domain or "").lower()
    if not domain:
        return float(c["unknown"])
    if domain.rsplit(".", 1)[-1] in c["tld"]:
        return float(c["tld"][domain.rsplit(".", 1)[-1]])
    if domain in c["major_news"]["domains"]:
        return float(c["major_news"]["score"])
    if domain in c["blogs_forums"]["domains"]:
        return float(c["blogs_forums"]["score"])
    return float(c["default"])
