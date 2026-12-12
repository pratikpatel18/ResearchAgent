import pytest

from tools.url_safety import (
    content_hash,
    is_safe_url,
    publisher_group,
    registrable_domain,
    safe_redirect,
    strip_tracking,
)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://10.0.0.5/x", "http://169.254.169.254/latest/meta-data",
    "file:///etc/passwd", "ftp://example.com/", "http://localhost:8000/", "http://[::1]/",
    "http://192.168.1.1/", "http://172.16.0.1/", "http://0.0.0.0/", "http://metadata.google.internal/",
    "http://service.internal/", "javascript:alert(1)", "http:///nohost", "",
])
def test_unsafe_urls_rejected(url):
    assert not is_safe_url(url)


@pytest.mark.parametrize("url", ["https://www.bbc.co.uk/news", "http://example.com/a?b=1", "https://8.8.8.8/"])
def test_public_urls_accepted(url):
    assert is_safe_url(url)


def test_redirect_to_private_ip_blocked_and_relative_ok():
    assert safe_redirect("https://example.com/a", "http://10.0.0.5/admin") is None
    assert safe_redirect("https://example.com/a", "http://169.254.169.254/") is None
    assert safe_redirect("https://example.com/a", "/b") == "https://example.com/b"


def test_registrable_domain_handles_multi_part_suffix():
    assert registrable_domain("bbc.co.uk") == "bbc.co.uk"
    assert registrable_domain("https://news.bbc.co.uk/story") == "bbc.co.uk"
    assert registrable_domain("https://blog.example.com/x") == "example.com"


def test_strip_tracking_params_only():
    u = strip_tracking("https://x.com/p?utm_source=a&id=7&fbclid=zz&gclid=1#frag")
    assert u == "https://x.com/p?id=7"


def test_publisher_group_default_and_yaml():
    assert publisher_group("prnewswire.com") == "wire"
    assert publisher_group("businesswire.com") == "wire"
    assert publisher_group("techdaily.example") == "techdaily.example"
    assert publisher_group("a.example", {"a.example": "g"}) == "g"


def test_content_hash_ignores_case_and_whitespace():
    assert content_hash("Hello   World\n") == content_hash("hello world")
    assert content_hash("a") != content_hash("b")
