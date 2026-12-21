"""Regression tests for extractor record integrity (audit invariants)."""

from dataset_factory.contracts import AcquiredObject
from dataset_factory.extractors import extract
from dataset_factory.hashing import sha256_text


def _item(tmp_path, name: str, data: bytes, *, source_id: str = "src-test") -> AcquiredObject:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return AcquiredObject(
        source_id=source_id,
        source_uri=f"file://{name}",
        local_path=path,
        raw_sha256="0" * 64,
        size_bytes=len(data),
        media_type="application/octet-stream",
        retrieved_at="2026-12-20T00:00:00+00:00",
        group_key="g",
        rights_status="verified",
        license="MIT",
        metadata={"original_path": str(path), "relative_path": name, "filename": name},
    )


def test_table_extraction_error_record_satisfies_audit_hash_rule(tmp_path):
    item = _item(tmp_path, "tsconfig.json", b'{\n  // comment\n  "a": 1,\n}')
    records = list(extract(item))
    assert len(records) == 1
    record = records[0]
    assert record["payload_type"] == "table"
    assert record["extraction_errors"]
    # The audit recomputes table-record hashes from payload_json.
    assert record["content_sha256"] == sha256_text(record["payload_json"])


def test_error_record_ids_are_unique_per_file(tmp_path):
    items = [
        _item(tmp_path, "a/tsconfig.json", b"{ broken"),
        _item(tmp_path, "b/tsconfig.json", b"{ broken"),
    ]
    ids = [record["record_id"] for item in items for record in extract(item)]
    assert len(ids) == 2
    assert len(set(ids)) == 2


def test_binary_assets_do_not_become_records(tmp_path):
    item = _item(tmp_path, "logo.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    assert list(extract(item)) == []


def test_text_extraction_unaffected(tmp_path):
    item = _item(tmp_path, "kernel.py", b"def add(a, b):\n    return a + b\n")
    records = list(extract(item))
    assert len(records) == 1
    record = records[0]
    assert record["payload_type"] == "code"
    assert record["content_sha256"] == sha256_text(record["content"])