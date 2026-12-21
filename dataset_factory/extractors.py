from __future__ import annotations

import csv
import html
import io
import json
import re
from pathlib import Path
from typing import Any, Iterable

import pyarrow.parquet as pq

from .contracts import AcquiredObject
from .hashing import canonical_json, sha256_text


CODE_EXTENSIONS = {
    ".c", ".cc", ".cpp", ".cs", ".go", ".h", ".hpp", ".java", ".js", ".kt",
    ".php", ".py", ".rb", ".rs", ".scala", ".sh", ".sql", ".swift", ".ts",
}
TEXT_EXTENSIONS = {
    ".md", ".markdown", ".rst", ".txt", ".html", ".htm", ".xml", ".yaml", ".yml",
}
TABLE_EXTENSIONS = {".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".parquet"}
BINARY_ASSET_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tiff",
    ".zip", ".gz", ".tgz", ".tar", ".bz2", ".xz", ".7z", ".rar",
    ".so", ".dylib", ".dll", ".a", ".o", ".obj", ".lib", ".exe",
    ".bin", ".safetensors", ".gguf", ".pt", ".pth", ".ckpt", ".h5", ".hdf5",
    ".onnx", ".tflite", ".pb",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp4", ".mov", ".avi", ".mkv", ".webm", ".mp3", ".wav", ".ogg", ".flac",
    ".class", ".jar", ".whl", ".egg", ".pyc",
    ".epub", ".mobi", ".azw", ".azw3", ".djvu",
}


def _path_for(item: AcquiredObject) -> Path:
    original = item.metadata.get("original_path") or item.metadata.get("filename") or "payload"
    return Path(str(original))


def _base_record(item: AcquiredObject, *, payload_type: str, path: str) -> dict[str, Any]:
    return {
        "source_id": item.source_id,
        "source_uri": item.source_uri,
        "raw_sha256": item.raw_sha256,
        "media_type": item.media_type,
        "payload_type": payload_type,
        "group_key": item.group_key,
        "path": path,
        "retrieved_at": item.retrieved_at,
        "event_time": None,
        "published_at": None,
        "available_at": item.retrieved_at,
        "revision_id": item.raw_sha256,
        "rights_status": item.rights_status,
        "license": item.license,
        "metadata": dict(item.metadata),
    }


def _record(item: AcquiredObject, *, payload_type: str, path: str, content: str, payload: Any) -> dict[str, Any]:
    base = _base_record(item, payload_type=payload_type, path=path)
    payload_json = canonical_json(payload)
    content_sha = sha256_text(content if payload_type != "table" else payload_json)
    identity = f"{item.source_id}:{path}:{content_sha}"
    return {
        **base,
        "record_id": f"rec-{sha256_text(identity)[:24]}",
        "content_sha256": content_sha,
        "size_bytes": len(
            (payload_json if payload_type == "table" else content).encode("utf-8")
        ),
        "content": content,
        "payload_json": payload_json,
        "extraction_errors": [],
    }


def _decode(data: bytes) -> str:
    return data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _html_text(value: str) -> str:
    value = re.sub(r"(?is)<(?:script|style)\b.*?</(?:script|style)>", " ", value)
    value = re.sub(r"(?s)<[^>]+>", " ", value)
    return re.sub(r"[ \t]+", " ", html.unescape(value)).strip()


def _table_rows(item: AcquiredObject, suffix: str, data: bytes) -> Iterable[dict[str, Any]]:
    path = str(item.metadata.get("relative_path") or item.metadata.get("filename") or "table")
    rows: Iterable[Any]
    if suffix in {".csv", ".tsv"}:
        dialect = "excel-tab" if suffix == ".tsv" else "excel"
        rows = csv.DictReader(io.StringIO(_decode(data)), dialect=dialect)
    elif suffix in {".jsonl", ".ndjson"}:
        rows = (
            json.loads(line) for line in _decode(data).splitlines() if line.strip()
        )
    elif suffix == ".json":
        value = json.loads(_decode(data))
        if isinstance(value, list):
            rows = [item if isinstance(item, dict) else {"value": item} for item in value]
        elif isinstance(value, dict) and len(value) == 1 and isinstance(next(iter(value.values())), list):
            rows = [item if isinstance(item, dict) else {"value": item} for item in next(iter(value.values()))]
        else:
            rows = [value if isinstance(value, dict) else {"value": value}]
    else:
        parquet = pq.ParquetFile(item.local_path)
        rows = (
            row
            for batch in parquet.iter_batches(batch_size=16_384)
            for row in batch.to_pylist()
        )
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            row = {"value": row}
        record = _record(
            item,
            payload_type="table",
            path=f"{path}#row={index}",
            content="",
            payload={"fields": row},
        )
        mapping = dict(item.metadata.get("field_mapping") or {})
        for target in ("event_time", "published_at", "available_at", "revision_id", "group_key"):
            source_field = mapping.get(target, target)
            if row.get(source_field) is not None:
                record[target] = str(row[source_field])
        yield record


def extract(item: AcquiredObject, requested_type: str = "auto") -> Iterable[dict[str, Any]]:
    path = _path_for(item)
    suffix = path.suffix.lower()
    data = item.local_path.read_bytes()
    payload_type = requested_type
    if payload_type == "auto":
        if suffix in CODE_EXTENSIONS:
            payload_type = "code"
        elif suffix in TABLE_EXTENSIONS or item.media_type in {
            "text/csv", "application/json", "application/x-ndjson", "application/vnd.apache.parquet"
        }:
            payload_type = "table"
        else:
            payload_type = "document"
    if suffix in BINARY_ASSET_EXTENSIONS:
        # Non-text assets remain immutable raw blobs with provenance in the
        # acquire-stage object log; they never become corpus records.
        return
    try:
        if payload_type == "table":
            yield from _table_rows(item, suffix, data)
            return
        if suffix == ".pdf" or item.media_type == "application/pdf":
            try:
                from pypdf import PdfReader
            except ImportError as error:
                raise RuntimeError("PDF extraction requires dataset-factory[pdf]") from error
            reader = PdfReader(io.BytesIO(data))
            for index, page in enumerate(reader.pages):
                text = page.extract_text() or ""
                # pypdf can emit lone surrogates (e.g. \ud835) for
                # math-alphanumeric glyphs; a single such character must
                # not abort extraction of the whole paper.
                text = text.encode("utf-8", errors="replace").decode("utf-8")
                yield _record(
                    item,
                    payload_type="document",
                    path=f"{path.name}#page={index + 1}",
                    content=text,
                    payload={"page": index + 1, "text": text, "page_count": len(reader.pages)},
                )
            return
        text = _decode(data)
        if suffix in {".html", ".htm"} or item.media_type == "text/html":
            text = _html_text(text)
        relative = str(item.metadata.get("relative_path") or item.metadata.get("filename") or path.name)
        yield _record(
            item,
            payload_type=payload_type,
            path=relative,
            content=text,
            payload={"text": text},
        )
    except Exception as error:
        base = _base_record(item, payload_type=payload_type, path=path.name)
        unique_path = (
            item.metadata.get("original_path")
            or item.metadata.get("relative_path")
            or path.name
        )
        yield {
            **base,
            "record_id": f"rec-{sha256_text(f'{item.source_id}:error:{unique_path}')[:24]}",
            # Keep the stored hash consistent with the audit invariant:
            # table records are hashed from payload_json, others from content.
            "content_sha256": sha256_text("{}" if payload_type == "table" else ""),
            "size_bytes": 0,
            "content": "",
            "payload_json": "{}",
            "extraction_errors": [f"{type(error).__name__}: {error}"],
        }
