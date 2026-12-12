"""SSRF guard and domain helpers. Pure functions; the MVP never fetches pages, URLs are validated before storage."""
import hashlib
import ipaddress
import re
import socket
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import tldextract
import yaml

_BLOCKED_HOSTS = {"localhost", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost")
_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|msclkid|mc_cid|mc_eid|ref|ref_src|igshid)$", re.IGNORECASE)
_extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)  # bundled PSL snapshot, no network


def _ip_ok(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified)


def is_safe_url(url: str, resolve_dns: bool = False) -> bool:
    try:
        p = urlsplit(url.strip())
        host = (p.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if p.scheme not in ("http", "https") or not host:
        return False
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        return False
    try:
        return _ip_ok(ipaddress.ip_address(host))
    except ValueError:
        pass  # a hostname
    if resolve_dns:
        try:
            return all(_ip_ok(ipaddress.ip_address(i[4][0])) for i in socket.getaddrinfo(host, None))
        except (socket.gaierror, ValueError):
            return False
    return True


def safe_redirect(base_url: str, location: str, resolve_dns: bool = False) -> str | None:
    """Resolve a Location header and re-validate it. None = blocked."""
    target = urljoin(base_url, location)
    return target if is_safe_url(target, resolve_dns) else None


def strip_tracking(url: str) -> str:
    p = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)]
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), ""))


def registrable_domain(url_or_host: str) -> str:
    host = urlsplit(url_or_host).hostname if "//" in url_or_host else url_or_host
    r = _extract(host or "")
    return r.top_domain_under_public_suffix.lower() if r.suffix else (host or "").lower()


@lru_cache
def _load_groups(path: str) -> dict[str, str]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf8")) or {}
    return {d: g for g, domains in data.get("groups", {}).items() for d in domains}


def publisher_group(domain: str, groups: dict[str, str] | None = None,
                    path: str = "config/publisher_groups.yaml") -> str:
    """Group name if the domain is in the YAML (or `groups`), else the domain itself."""
    m = groups if groups is not None else _load_groups(path)
    return m.get(domain.lower(), domain.lower())


def content_hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", text.strip().lower()).encode()).hexdigest()
