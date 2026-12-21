from __future__ import annotations

import urllib.error
import urllib.request

import pytest

from dataset_factory.adapters import (
    CrawlAdapter,
    HttpAdapter,
    _PublicRedirectHandler,
    _assert_public_http_url,
)
from dataset_factory.models import SourceCandidate


class _Response:
    def __init__(self, url: str, body: bytes, content_type: str):
        self.url = url
        self.body = body
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self, maximum: int) -> bytes:
        return self.body[:maximum]

    def geturl(self) -> str:
        return self.url


def test_bounded_crawl_discovers_pages_and_respects_robots_and_depth(tmp_path, monkeypatch):
    pages = {
        "https://example.test/robots.txt": (
            b"User-agent: *\nDisallow: /blocked\n",
            "text/plain",
        ),
        "https://example.test/index": (
            b'<a href="/a">A</a><a href="/blocked">blocked</a>',
            "text/html; charset=utf-8",
        ),
        "https://example.test/a": (
            b'<a href="/b">B</a><a href="/a?duplicate=1">duplicate</a>',
            "text/html; charset=utf-8",
        ),
        "https://example.test/b": (b"depth two", "text/html; charset=utf-8"),
        "https://example.test/blocked": (b"must not be acquired", "text/html"),
    }
    requested = []

    def open_public(request, **_):
        url = request.full_url
        requested.append(url)
        if url not in pages:
            raise urllib.error.HTTPError(url, 404, "not found", {}, None)
        body, content_type = pages[url]
        return _Response(url, body, content_type)

    monkeypatch.setattr("dataset_factory.adapters._open_public_http", open_public)
    monkeypatch.setattr(
        "dataset_factory.adapters.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    source = SourceCandidate.from_dict(
        {
            "uri": "https://example.test/index",
            "source_kind": "crawl",
            "payload_type": "document",
            "rights": {"status": "verified", "license": "CC0-1.0"},
            "options": {
                "max_pages": 10,
                "max_depth": 1,
                "request_delay_seconds": 0,
                "max_bytes": 1024,
                "max_total_bytes": 4096,
            },
        }
    )
    rows = list(CrawlAdapter().acquire(source, tmp_path / "raw"))

    assert [row.source_uri for row in rows] == [
        "https://example.test/index",
        "https://example.test/a",
    ]
    assert rows[1].metadata["discovered_from"] == rows[0].source_uri
    assert "https://example.test/blocked" not in requested


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/private",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/private",
        "file:///etc/passwd",
        "https://user:secret@example.com/data",
    ],
)
def test_network_policy_rejects_local_or_credentialed_targets(url):
    with pytest.raises(ValueError):
        _assert_public_http_url(url)


def test_network_policy_rejects_hostname_resolving_to_private_address(monkeypatch):
    monkeypatch.setattr(
        "dataset_factory.adapters.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("10.1.2.3", 443))],
    )
    with pytest.raises(ValueError, match="non-public"):
        _assert_public_http_url("https://example.test/data")


def test_redirect_handler_rejects_private_redirects():
    handler = _PublicRedirectHandler(None, False)
    with pytest.raises(ValueError, match="non-public"):
        handler.redirect_request(
            urllib.request.Request("https://example.com/data"),
            None,
            302,
            "Found",
            {},
            "http://127.0.0.1/admin",
        )


def test_http_adapter_rechecks_final_url_before_reading(tmp_path, monkeypatch):
    response = _Response("http://127.0.0.1/admin", b"secret", "text/plain")
    monkeypatch.setattr(
        "dataset_factory.adapters._open_public_http", lambda *_args, **_kwargs: response
    )
    monkeypatch.setattr(
        "dataset_factory.adapters.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    source = SourceCandidate.from_dict(
        {
            "uri": "https://example.test/data",
            "source_kind": "http",
            "rights": {"status": "verified", "license": "CC0-1.0"},
        }
    )
    with pytest.raises(ValueError, match="non-public"):
        list(HttpAdapter().acquire(source, tmp_path / "raw"))


def test_http_adapter_skips_missing_documents(tmp_path, monkeypatch):
    def missing(request, **kwargs):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr("dataset_factory.adapters._open_public_http", missing)
    source = SourceCandidate.from_dict(
        {
            "uri": "https://example.test/withdrawn.pdf",
            "source_kind": "http",
            "rights": {"status": "verified", "license": "CC0-1.0"},
        }
    )
    assert list(HttpAdapter().acquire(source, tmp_path / "raw")) == []


def test_http_adapter_raises_on_server_errors(tmp_path, monkeypatch):
    def boom(request, **kwargs):
        raise urllib.error.HTTPError(request.full_url, 500, "Server Error", {}, None)

    monkeypatch.setattr("dataset_factory.adapters._open_public_http", boom)
    monkeypatch.setattr("dataset_factory.adapters.time.sleep", lambda *_args: None)
    source = SourceCandidate.from_dict(
        {
            "uri": "https://example.test/data",
            "source_kind": "http",
            "rights": {"status": "verified", "license": "CC0-1.0"},
        }
    )
    with pytest.raises(urllib.error.HTTPError):
        list(HttpAdapter().acquire(source, tmp_path / "raw"))


def test_http_adapter_retries_transient_server_errors(tmp_path, monkeypatch):
    calls = {"n": 0}

    def flaky(request, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise urllib.error.HTTPError(request.full_url, 503, "Unavailable", {}, None)
        return _Response("https://example.test/data", b"payload", "text/plain")

    monkeypatch.setattr("dataset_factory.adapters._open_public_http", flaky)
    monkeypatch.setattr("dataset_factory.adapters.time.sleep", lambda *_args: None)
    monkeypatch.setattr(
        "dataset_factory.adapters.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    source = SourceCandidate.from_dict(
        {
            "uri": "https://example.test/data",
            "source_kind": "http",
            "rights": {"status": "verified", "license": "CC0-1.0"},
        }
    )
    objects = list(HttpAdapter().acquire(source, tmp_path / "raw"))
    assert len(objects) == 1
    assert calls["n"] == 3
