from __future__ import annotations

import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from dataset_factory.models import DatasetSpec, ResearchEvidence
from dataset_factory.contracts import TransformResult, ValidationFinding
from dataset_factory.hashing import sha256_text
from dataset_factory.plugins import (
    candidate_oracles,
    duplicate_clusterers,
    transformers,
    validators,
)
from dataset_factory.runner import PipelineRunner
from dataset_factory.store import RunStore


def test_default_plugin_registry_is_domain_neutral():
    assert validators() == []
    assert transformers() == []
    assert duplicate_clusterers() == []
    assert candidate_oracles() == []


def spec_for(path: Path, **overrides):
    value = {
        "name": "portable-fixture",
        "question": "Build a small, licensed mixed-type fixture.",
        "intended_uses": ["pipeline validation", "language-model training"],
        "as_of": "2026-07-20T00:00:00Z",
        "publication_target": "private",
        "sources": [
            {
                "uri": str(path),
                "source_kind": "directory",
                "payload_type": "auto",
                "rights": {
                    "status": "verified",
                    "license": "CC0-1.0",
                    "evidence_uri": "https://creativecommons.org/publicdomain/zero/1.0/",
                },
            }
        ],
        "split": {
            "strategy": "group_hash",
            "seed": "fixture",
            "train_bps": 10000,
            "validation_bps": 0,
            "test_bps": 0,
        },
        "sft": {"recipes": ["existing_labels", "deterministic_pair"]},
    }
    value.update(overrides)
    return value


def test_contract_rejects_unlicensed_verified_source(tmp_path):
    value = spec_for(tmp_path)
    value["sources"][0]["rights"] = {"status": "verified"}
    try:
        DatasetSpec.from_dict(value)
    except ValueError as error:
        assert "license" in str(error)
    else:
        raise AssertionError("verified source without a license was accepted")


def test_contract_rejects_nonpositive_scratch_budget(tmp_path):
    value = spec_for(tmp_path)
    value["budget"] = {"maximum_scratch_gib": 0}
    with pytest.raises(ValueError, match="maximum_scratch_gib"):
        DatasetSpec.from_dict(value)


def test_version_two_contract_requires_training_useful_dataset_design(tmp_path):
    value = spec_for(tmp_path)
    value["spec_version"] = 2
    with pytest.raises(ValueError, match="metadata.dataset_design"):
        DatasetSpec.from_dict(value)
    value["metadata"] = {
        "dataset_design": {
            "unit_of_observation": "one licensed document",
            "intended_model_behaviors": ["answer grounded questions"],
            "target_record_types": ["document"],
            "coverage_dimensions": ["time", "source perspective"],
            "quality_targets": ["no cross-source split leakage"],
            "held_out_evaluations": ["answer a held-out source comparison"],
            "known_gaps": ["small fixture coverage"],
        }
    }
    assert DatasetSpec.from_dict(value).spec_version == 2


def test_full_run_creates_audit_corpus_and_sft(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "guide.md").write_text("# Current practice\n\nUse explicit errors.\n")
    (inputs / "pairs.jsonl").write_text(
        json.dumps({"question": "What is deterministic?", "answer": "The same input gives the same output."}) + "\n"
    )
    (inputs / "duplicate.txt").write_text("# Current practice\n\nUse explicit errors.\n")

    store = RunStore.create("fixture research", home=tmp_path / "home")
    evidence_id = store.add_evidence(
        ResearchEvidence.from_dict(
            {
                "query": "fixture licensing",
                "source_uri": "https://example.test/fixture",
                "claims": ["The fixture is CC0."],
                "selection_reason": "Exercises all required output paths.",
            }
        )
    )
    assert evidence_id.startswith("ev-")
    proposal = store.propose_spec(spec_for(inputs))
    assert proposal.sha256
    store.approve()

    status = PipelineRunner(store).run()
    by_stage = {row["stage"]: row for row in status["stages"]}
    for stage in ("audit", "corpus", "sft", "rights", "publish"):
        assert by_stage[stage]["status"] == "complete"

    audit = json.loads((store.run_dir / "artifacts/audit/audit-report.json").read_text())
    assert audit["passed"] is True
    assert audit["status_counts"]["eligible"] == 2
    assert audit["status_counts"]["excluded"] == 1

    corpus = pq.read_table(store.run_dir / "artifacts/corpus/data/split=train/part-00000.parquet")
    assert corpus.num_rows == 2
    assert corpus.column("split").to_pylist() == ["train", "train"]
    sft = pq.read_table(store.run_dir / "artifacts/sft/train.parquet").to_pylist()
    assert len(sft) == 1
    assert sft[0]["output"] == "The same input gives the same output."

    resumed = PipelineRunner(store).run()
    assert {row["stage"]: row["status"] for row in resumed["stages"]}["publish"] == "complete"
    assert resumed["progress"] == {
        "completed_stages": 11,
        "next_stage": None,
        "remaining_stages": 0,
        "total_stages": 11,
    }


def test_unknown_rights_are_quarantined(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "unknown.txt").write_text("Potentially useful, but rights are not established.")
    value = spec_for(inputs)
    value["sources"][0]["rights"] = {"status": "unknown"}
    store = RunStore.create("rights quarantine", home=tmp_path / "home")
    store.propose_spec(value)
    store.approve()
    with pytest.raises(RuntimeError, match="not publication-ready"):
        PipelineRunner(store).run()
    audit = json.loads((store.run_dir / "artifacts/audit/audit-report.json").read_text())
    assert audit["status_counts"] == {"quarantine": 1}
    assert audit["eligible_split_counts"] == {}
    readiness = json.loads((store.run_dir / "artifacts/publish/publish-readiness.json").read_text())
    assert readiness["ready"] is False
    assert readiness["corpus_record_count"] == 0


@pytest.mark.parametrize(
    ("spec_name", "expected_splits"),
    [
        ("ddr-local-pilot.json", {"train": 1, "validation": 1, "test": 1}),
        ("investor-local-pilot.json", {"train": 1, "validation": 1, "test": 1}),
    ],
)
def test_reference_specs_build_from_question_to_artifacts(tmp_path, spec_name, expected_splits):
    root = Path(__file__).resolve().parent.parent
    value = json.loads((root / "examples" / "specs" / spec_name).read_text())
    for source in value["sources"]:
        uri = Path(source["uri"])
        if not uri.is_absolute():
            source["uri"] = str(root / uri)
    store = RunStore.create(value["question"], home=tmp_path / "home")
    store.propose_spec(value)
    store.approve()
    PipelineRunner(store).run()
    manifest = json.loads((store.run_dir / "artifacts/corpus/manifest.json").read_text())
    assert manifest["split_counts"] == expected_splits
    assert (store.run_dir / "artifacts/corpus/SHA256SUMS").is_file()
    assert (store.run_dir / "artifacts/sft/not-applicable.json").is_file()


def test_validator_plugin_can_quarantine_but_not_directly_accept(tmp_path):
    class FixtureValidator:
        name = "fixture"

        def applies_to(self, payload_type):
            return payload_type == "document"

        def validate(self, record):
            return [ValidationFinding("manual-review", "quarantine")]

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "record.txt").write_text("This otherwise eligible record needs review.")
    store = RunStore.create("plugin fixture", home=tmp_path / "home")
    store.propose_spec(spec_for(inputs))
    store.approve()
    runner = PipelineRunner(store, validators=[FixtureValidator()])
    runner.acquire()
    runner.normalize()
    result = runner.sanitize()
    assert result["status_counts"] == {"quarantine": 1}
    assert result["validator_findings"] == {"validator:fixture:manual-review": 1}


def test_deterministic_transform_plugin_builds_grounded_pair(tmp_path):
    class FixtureTransformer:
        name = "fixture-transform"

        def applies_to(self, records, spec):
            return "deterministic_transform" in spec.sft.recipes

        def transform(self, records, spec, work_dir):
            original = records[0]
            before = original["content"]
            after = before.replace("draft", "reviewed")
            transformed = {**original, "content": after, "content_sha256": sha256_text(after)}
            return TransformResult(
                records=[transformed],
                sft_candidates=[
                    {
                        "kind": "transform",
                        "view": "full",
                        "recipe": "fixture-deterministic-transform",
                        "instruction": "Apply the reviewed deterministic revision.",
                        "before": before,
                        "after": after,
                        "before_sha256": sha256_text(before),
                        "after_sha256": sha256_text(after),
                        "original_content_sha256": sha256_text(before),
                        "fixed_content_sha256": sha256_text(after),
                        "evidence_record_id": original["record_id"],
                        "validated": True,
                        "metadata": {"view": "full", "changed_line_fraction": 1.0},
                    }
                ],
                report={"transformed": 1},
            )

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "record.txt").write_text("draft publication record")
    value = spec_for(inputs)
    value["sft"] = {
        "recipes": ["deterministic_transform"],
        "allow_synthetic": False,
    }
    store = RunStore.create("generic transform fixture", home=tmp_path / "home")
    store.propose_spec(value)
    store.approve()
    status = PipelineRunner(store, transformers=[FixtureTransformer()]).run()

    assert status["run_state"] == "complete"
    examples = pq.read_table(store.run_dir / "artifacts/sft/train.parquet").to_pylist()
    assert len(examples) == 1
    assert examples[0]["recipe"] == "fixture-deterministic-transform"
    assert examples[0]["input"] == "draft publication record"
    assert examples[0]["output"] == "reviewed publication record"


def test_table_duplicate_hash_ignores_row_position(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "rows.jsonl").write_text('{"key":"same","value":1}\n{"key":"same","value":1}\n')
    store = RunStore.create("table dedup", home=tmp_path / "home")
    store.propose_spec(spec_for(inputs))
    store.approve()
    runner = PipelineRunner(store)
    runner.acquire()
    runner.normalize()
    runner.sanitize()
    result = runner.index()
    assert result["record_count"] == 2
    assert result["unique_content_count"] == 1
    assert result["exact_duplicate_count"] == 1
