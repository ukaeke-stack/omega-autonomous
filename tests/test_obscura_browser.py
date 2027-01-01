import pytest

from omega_autonomous.obscura_browser import validate_public_url
from omega_autonomous.worker import default_registry


@pytest.mark.parametrize("url", ["https://example.com", "http://news.example.org/path?q=1"])
def test_validate_public_http_urls(url):
    assert validate_public_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://localhost",
        "http://service.local",
        "http://127.0.0.1",
        "http://10.0.0.5",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "https://user:password@example.com",
        "not-a-url",
    ],
)
def test_reject_unsafe_urls(url):
    with pytest.raises(ValueError):
        validate_public_url(url)


def test_reject_non_string_and_oversized_url():
    with pytest.raises(ValueError):
        validate_public_url(None)
    with pytest.raises(ValueError):
        validate_public_url("https://example.com/" + "a" * 2048)


def test_obscura_handler_is_registered():
    assert default_registry().get("obscura.observe") is not None
