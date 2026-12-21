from __future__ import annotations

import json
import threading
import time
import urllib.error
from pathlib import Path

import pytest

from dataset_factory.models import ResearchEvidence
from dataset_factory.runner import PipelineRunner, RunPaused
from dataset_factory.store import RunStore


class _Response:
    def __init__(self, url: str, body: bytes, content_type: str = "text/plain"):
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


def _spec(count: int, workers: int, uris: list[str] | None = None) -> dict:
    uris = uris or [f"https://example.test/paper-{i}" for i in range(count)]
    return {
        "spec_version": 2,
        "name": "parallel-fixture",
        "question": "Validate parallel HTTP acquisition.",
        "intended_uses": ["training"],
        "as_of": "2026-12-20T00:00:00Z",
        "publication_target": "private",
        "metadata": {
            "dataset_design": {
                "unit_of_observation": "one fetched document",
                "intended_model_behaviors": ["acquire concurrently without corruption"],
                "target_record_types": ["text document"],
                "coverage_dimensions": ["source count"],
                "quality_targets": ["checkpoint always matches on-disk logs"],
                "held_out_evaluations": ["group-hash holdout"],
                "known_gaps": ["fixture only"],
            }
        },
        "sources": [
            {
                "uri": uri,
                "source_kind": "http",
                "payload_type": "auto",
                "group_key": f"group-{i}",
                "selection_reason": "parallel acquire fixture",
                "rights": {"status": "verified", "license": "CC0-1.0"},
                "options": {"request_delay_seconds": 0},
            }
            for i, uri in enumerate(uris)
        ],
        "budget": {"acquire_workers": workers, "minimum_free_gib": 0},
    }


def _store(tmp_path: Path, value: dict) -> RunStore:
    store = RunStore.create("parallel fixture", home=tmp_path / "home")
    store.add_evidence(
        ResearchEvidence.from_dict(
            {
                "query": "parallel fixture",
                "source_uri": "https://example.test/fixture",
                "claims": ["fixture is CC0"],
                "selection_reason": "parallel acquire validation",
            }
        )
    )
    store.propose_spec(value)
    store.approve()
    return store


def _fake_server(monkeypatch, bodies: dict[str, bytes], delay: float = 0.05, on_serve=None):
    state = {"active": 0, "max_active": 0, "served": 0}
    lock = threading.Lock()

    def fake(request, **_kwargs):
        url = request.full_url
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            state["served"] += 1
            served = state["served"]
        try:
            if delay:
                time.sleep(delay)
            if on_serve is not None:
                on_serve(served)
            if url not in bodies:
                raise urllib.error.HTTPError(url, 404, "not found", {}, None)
            return _Response(url, bodies[url])
        finally:
            with lock:
                state["active"] -= 1

    monkeypatch.setattr("dataset_factory.adapters._open_public_http", fake)
    monkeypatch.setattr(
        "dataset_factory.adapters.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    return state


def _objects(store: RunStore) -> list[dict]:
    path = store.run_dir / "artifacts" / "acquire" / "objects.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_parallel_acquire_completes_all_sources(tmp_path, monkeypatch):
    uris = [f"https://example.test/paper-{i}" for i in range(20)]
    bodies = {uri: f"paper {i} unique body".encode() for i, uri in enumerate(uris)}
    state = _fake_server(monkeypatch, bodies, delay=0.05)
    store = _store(tmp_path, _spec(20, workers=4))

    status = PipelineRunner(store).run()
    by_stage = {row["stage"]: row for row in status["stages"]}
    assert by_stage["acquire"]["status"] == "complete"
    rows = _objects(store)
    assert len(rows) == 20
    assert {row["source_index"] for row in rows} == set(range(20))
    assert state["max_active"] >= 2, "workers never overlapped; parallelism not engaged"


def test_parallel_acquire_pause_is_resumable(tmp_path, monkeypatch):
    uris = [f"https://example.test/paper-{i}" for i in range(24)]
    bodies = {uri: f"paper {i} body".encode() for i, uri in enumerate(uris)}
    holder: dict[str, RunStore] = {}

    def pause_after_four(served: int) -> None:
        if served == 4:
            holder["store"].request_control("pause", "test pause")

    _fake_server(monkeypatch, bodies, delay=0.1, on_serve=pause_after_four)
    store = _store(tmp_path, _spec(24, workers=4))
    holder["store"] = store

    with pytest.raises(RunPaused):
        PipelineRunner(store).run()

    building = store.run_dir / "artifacts" / ".acquire.building"
    checkpoint = json.loads((building / "completed-sources.json").read_text())
    checkpointed = set(checkpoint["source_indexes"])
    assert checkpointed, "pause landed before any source completed"
    for index in checkpointed:
        log = building / "source-objects" / f"{index:06d}.jsonl"
        assert log.is_file() and log.read_text().strip(), f"checkpointed source {index} has no log"
    for index in range(24):
        if index not in checkpointed:
            log = building / "source-objects" / f"{index:06d}.jsonl"
            assert not log.exists() or not log.read_text().strip()

    store.request_control("resume")
    status = PipelineRunner(store).run()
    by_stage = {row["stage"]: row for row in status["stages"]}
    assert by_stage["acquire"]["status"] == "complete"
    rows = _objects(store)
    assert len(rows) == 24
    assert sorted(row["source_index"] for row in rows) == list(range(24))


def test_parallel_acquire_failure_isolates_and_resumes(tmp_path, monkeypatch):
    uris = [f"https://example.test/paper-{i}" for i in range(10)]
    bodies = {uri: f"paper {i} body".encode() for i, uri in enumerate(uris)}
    failing = {"on": True}

    def fake(request, **_kwargs):
        url = request.full_url
        if failing["on"] and url == uris[3]:
            raise urllib.error.HTTPError(url, 500, "server error", {}, None)
        if url not in bodies:
            raise urllib.error.HTTPError(url, 404, "not found", {}, None)
        return _Response(url, bodies[url])

    monkeypatch.setattr("dataset_factory.adapters._open_public_http", fake)
    monkeypatch.setattr("dataset_factory.adapters.time.sleep", lambda *_args: None)
    monkeypatch.setattr(
        "dataset_factory.adapters.socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    store = _store(tmp_path, _spec(10, workers=4))

    with pytest.raises(urllib.error.HTTPError):
        PipelineRunner(store).run()

    building = store.run_dir / "artifacts" / ".acquire.building"
    checkpoint = json.loads((building / "completed-sources.json").read_text())
    checkpointed = set(checkpoint["source_indexes"])
    assert 3 not in checkpointed
    assert not (building / "source-objects" / "000003.jsonl").exists()
    assert checkpointed, "no good sources checkpointed"
    for index in checkpointed:
        log = building / "source-objects" / f"{index:06d}.jsonl"
        assert log.is_file() and log.read_text().strip(), f"checkpointed source {index} has no log"

    failing["on"] = False
    status = PipelineRunner(store).run()
    by_stage = {row["stage"]: row for row in status["stages"]}
    assert by_stage["acquire"]["status"] == "complete"
    assert len(_objects(store)) == 10


def test_parallel_acquire_duplicate_url_safe(tmp_path, monkeypatch):
    uris = ["https://example.test/shared", "https://example.test/shared"]
    bodies = {"https://example.test/shared": b"shared body"}
    _fake_server(monkeypatch, bodies, delay=0.05)
    store = _store(tmp_path, _spec(2, workers=4, uris=uris))

    status = PipelineRunner(store).run()
    by_stage = {row["stage"]: row for row in status["stages"]}
    assert by_stage["acquire"]["status"] == "complete"
    rows = _objects(store)
    assert len(rows) == 2
    assert rows[0]["raw_sha256"] == rows[1]["raw_sha256"]
    blobs = list((store.run_dir / "artifacts" / "acquire" / "blobs").rglob("*"))
    assert len([b for b in blobs if b.is_file()]) == 1
