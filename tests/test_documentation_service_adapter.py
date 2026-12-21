from __future__ import annotations

import hashlib
import json

import pytest

from dataset_factory.adapters import AdapterRegistry, DocumentationServiceAdapter
from dataset_factory.models import SourceCandidate


class _FakeResponse:
    def __init__(self, status_code: int, content: bytes):
        self.status_code = status_code
        self.content = content


def _source() -> SourceCandidate:
    return SourceCandidate.from_dict(
        {
            "uri": "https://documentation-service.arm.com/documentation/100798/latest",
            "source_kind": "arm-docs",
            "rights": {"status": "unknown"},
            "options": {"timeout": 30, "max_bytes": 1024},
        }
    )


def _patch_get(monkeypatch, routes: dict[str, list[_FakeResponse]]):
    calls: list[str] = []

    def fake_get(url: str, timeout: int) -> _FakeResponse:
        calls.append(url)
        queue = routes[url]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(DocumentationServiceAdapter, "_get", staticmethod(fake_get))
    return calls


def test_documentation_service_resolves_pdf_resource(tmp_path, monkeypatch):
    root = json.dumps(
        {
            "title": "Arm Cortex-A76 Core Technical Reference Manual",
            "versionLabel": "0401",
            "_links": {
                "resources": [
                    {"name": "figure.png", "extension": "png", "href": "https://documentation-service.arm.com/static/aaa?token="},
                    {
                        "name": "arm_cortex_a76_trm_100798_0401_01_en.pdf",
                        "extension": "pdf",
                        "href": "https://documentation-service.arm.com/static/bbb?token=",
                    },
                ]
            },
        }
    ).encode()
    pdf = b"%PDF-1.7 fake manual bytes"
    _patch_get(
        monkeypatch,
        {
            "https://documentation-service.arm.com/documentation/100798/latest": [_FakeResponse(200, root)],
            "https://documentation-service.arm.com/static/bbb?token=": [_FakeResponse(200, pdf)],
        },
    )
    objects = list(DocumentationServiceAdapter().acquire(_source(), tmp_path / "raw"))
    assert len(objects) == 1
    obj = objects[0]
    assert obj.media_type == "application/pdf"
    assert obj.raw_sha256 == hashlib.sha256(pdf).hexdigest()
    assert obj.local_path.is_file()
    assert obj.metadata["doc_id"] == "100798"
    assert obj.metadata["doc_title"].startswith("Arm Cortex-A76")
    assert obj.metadata["doc_version"] == "0401"
    assert obj.source_uri.endswith("static/bbb?token=")


def test_documentation_service_no_pdf_resource_raises(tmp_path, monkeypatch):
    root = json.dumps({"title": "Empty", "_links": {"resources": []}}).encode()
    _patch_get(
        monkeypatch,
        {"https://documentation-service.arm.com/documentation/100798/latest": [_FakeResponse(200, root)]},
    )
    with pytest.raises(RuntimeError, match="no pdf resource"):
        list(DocumentationServiceAdapter().acquire(_source(), tmp_path / "raw"))


def test_documentation_service_retries_transient_server_errors(tmp_path, monkeypatch):
    monkeypatch.setattr("dataset_factory.adapters.time.sleep", lambda *_args: None)
    root = json.dumps(
        {
            "title": "Doc",
            "_links": {
                "resources": [
                    {"name": "manual.pdf", "extension": "pdf", "href": "https://documentation-service.arm.com/static/ccc?token="}
                ]
            },
        }
    ).encode()
    _patch_get(
        monkeypatch,
        {
            "https://documentation-service.arm.com/documentation/100798/latest": [
                _FakeResponse(503, b""),
                _FakeResponse(200, root),
            ],
            "https://documentation-service.arm.com/static/ccc?token=": [_FakeResponse(200, b"%PDF-1.7 ok")],
        },
    )
    objects = list(DocumentationServiceAdapter().acquire(_source(), tmp_path / "raw"))
    assert len(objects) == 1


def test_registry_resolves_arm_docs_sources():
    assert isinstance(AdapterRegistry().resolve(_source()), DocumentationServiceAdapter)
