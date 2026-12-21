from __future__ import annotations

from pathlib import Path

import pyarrow.parquet as pq

from dataset_factory.models import ResearchEvidence
from dataset_factory.runner import PipelineRunner
from dataset_factory.store import RunStore


def _spec(inputs: Path, workers: int) -> dict:
    return {
        "spec_version": 2,
        "name": "normalize-fixture",
        "question": "Validate parallel normalization.",
        "intended_uses": ["pipeline validation"],
        "as_of": "2026-12-20T00:00:00Z",
        "publication_target": "private",
        "metadata": {
            "dataset_design": {
                "unit_of_observation": "one document",
                "intended_model_behaviors": ["normalize identically under parallelism"],
                "target_record_types": ["document"],
                "coverage_dimensions": ["source count"],
                "quality_targets": ["record hashes match sequential extraction"],
                "held_out_evaluations": ["group-hash holdout"],
                "known_gaps": ["fixture only"],
            }
        },
        "sources": [
            {
                "uri": str(inputs),
                "source_kind": "directory",
                "payload_type": "auto",
                "rights": {"status": "verified", "license": "CC0-1.0"},
            }
        ],
        "split": {
            "strategy": "group_hash",
            "seed": "fixture",
            "train_bps": 10000,
            "validation_bps": 0,
            "test_bps": 0,
        },
        "budget": {"normalize_workers": workers},
    }


def _run_normalize_only(tmp_path: Path, inputs: Path, workers: int) -> RunStore:
    store = RunStore.create("normalize only", home=tmp_path / f"home-{workers}")
    store.add_evidence(
        ResearchEvidence.from_dict(
            {
                "query": "normalize fixture",
                "source_uri": "https://example.test/fixture",
                "claims": ["fixture is CC0"],
                "selection_reason": "parallel normalize validation",
            }
        )
    )
    store.propose_spec(_spec(inputs, workers))
    store.approve()
    runner = PipelineRunner(store)
    runner.acquire()
    runner.normalize()
    return store


def test_parallel_normalize_matches_sequential(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    for i in range(12):
        (inputs / f"doc-{i:02d}.txt").write_text(
            f"Document {i}: unique content about kernels and inference, paragraph {i}.\n"
            "Second line with more text for extraction.\n"
        )
    (inputs / "guide.md").write_text("# Guide\n\nUse explicit errors.\n")

    seq = _run_normalize_only(tmp_path, inputs, workers=1)
    par = _run_normalize_only(tmp_path, inputs, workers=4)

    def fingerprint(store: RunStore):
        table = pq.read_table(store.run_dir / "artifacts" / "normalize" / "records.parquet")
        rows = table.to_pylist()
        return sorted((r["record_id"], r["content_sha256"], r["path"]) for r in rows)

    assert fingerprint(par) == fingerprint(seq)
    assert len(fingerprint(par)) == 13
