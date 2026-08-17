from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pyarrow.parquet as pq
from starlette.testclient import TestClient

from dataset_factory.runner import PipelineRunner
from dataset_factory.store import RunStore
from dataset_factory.web import create_app
from dataset_factory.workflow import claim_next, create_brief, submit_agent_result


def _spec(path: Path) -> dict:
    return {
        "name": "workflow-fixture",
        "question": "Build an auditable fixture.",
        "intended_uses": ["pipeline validation"],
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
            "train_bps": 10000,
            "validation_bps": 0,
            "test_bps": 0,
        },
        "sft": {"recipes": ["existing_labels"], "allow_synthetic": False},
    }


def test_agent_workflow_claims_research_and_hands_off_to_human(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "record.txt").write_text("Licensed evidence.")
    home = tmp_path / "home"
    store = create_brief("Build a fixture", home=home)
    task = claim_next("test-agent", home=home, lease_seconds=60)
    assert task and task["request_type"] == "research_spec"
    assert "bulk acquisition" in task["payload"]["instruction"]
    assert claim_next("test-agent", home=home)["request_id"] == task["request_id"]
    result = submit_agent_result(
        store,
        task["request_id"],
        {
            "evidence": [
                {
                    "query": "fixture license",
                    "source_uri": "https://example.test/fixture",
                    "claims": ["The test fixture is CC0."],
                    "selection_reason": "Exercises the deterministic handoff.",
                    "rights_evidence_uri": "https://creativecommons.org/publicdomain/zero/1.0/",
                }
            ],
            "specification": _spec(inputs),
        },
    )
    assert result["status"] == "awaiting_human"
    assert store.status()["run_state"] == "awaiting_human"
    assert store.get_meta("approved_spec_sha256") is None


def test_generic_brief_reaches_chatml_and_publish_readiness(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "training.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "instruction": "Summarize the reported market segment.",
                        "input": "North American industrial equipment",
                        "output": "The record describes a North American industrial equipment segment.",
                    }
                ),
                json.dumps(
                    {
                        "instruction": "Identify the geography in this record.",
                        "input": "Manufacturers serving Canada, Mexico, and the United States",
                        "output": "The geography is North America.",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    home = tmp_path / "home"
    store = create_brief("Create a training dataset about a North American industry", home=home)
    task = claim_next("acceptance-agent", home=home, lease_seconds=60)
    assert task is not None
    submit_agent_result(
        store,
        task["request_id"],
        {
            "evidence": [
                {
                    "query": "North American industry fixture rights",
                    "source_uri": "https://example.test/industry-fixture",
                    "claims": ["The repository-owned acceptance fixture is CC0."],
                    "selection_reason": "Exercises a domain-neutral labeled-data workflow.",
                    "rights_evidence_uri": "https://creativecommons.org/publicdomain/zero/1.0/",
                }
            ],
            "specification": _spec(inputs),
        },
    )
    assert store.status()["run_state"] == "awaiting_human"

    store.approve()
    status = PipelineRunner(store).run()

    assert status["run_state"] == "complete"
    sft = pq.read_table(store.run_dir / "artifacts/sft/train.parquet").to_pylist()
    assert len(sft) == 2
    chatml = pq.read_table(
        store.run_dir / "artifacts/sft/chatml/train.parquet"
    ).to_pylist()
    assert len(chatml) == 2
    assert [message["role"] for message in chatml[0]["messages"]] == [
        "user",
        "assistant",
    ]
    readiness = json.loads(
        (store.run_dir / "artifacts/publish/publish-readiness.json").read_text()
    )
    assert readiness["ready"] is True


def test_dashboard_auth_credentials_and_streamed_download(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "LICENSE").write_text("Fixture license text")
    (inputs / "record.txt").write_text("A useful licensed record.")
    home = tmp_path / "home"
    store = RunStore.create("dashboard fixture", home=home)
    specification = _spec(inputs)
    specification["sources"][0]["options"] = {
        "headers": {"Authorization": "env:FIXTURE_TOKEN"}
    }
    store.propose_spec(specification)
    store.approve()
    PipelineRunner(store).run()

    app = create_app(home)
    client = TestClient(app)
    assert client.get("/api/runs").status_code == 401
    assert client.get("/session/not-the-token").status_code == 403
    established = client.get(f"/session/{app.state.ui_token}")
    assert established.status_code == 200

    detail = client.get(f"/api/runs/{store.get_meta('run_id')}").json()
    assert detail["credentials"] == [{"name": "FIXTURE_TOKEN", "available": False}]
    response = client.post(
        "/api/credentials",
        headers={"Origin": "http://127.0.0.1:8765", "X-Dataset-Factory": "dashboard"},
        json={"name": "FIXTURE_TOKEN", "value": "local-secret"},
    )
    assert response.json() == {"name": "FIXTURE_TOKEN", "available": True}
    assert "local-secret" not in json.dumps(client.get("/api/runs").json())
    assert (home / "credentials.json").stat().st_mode & 0o777 == 0o600

    archive = client.get(
        f"/api/runs/{store.get_meta('run_id')}/artifacts/rights"
    )
    assert archive.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(archive.content), mode="r:gz") as bundle:
        names = set(bundle.getnames())
    assert "rights/rights-report.json" in names
    assert "rights/THIRD_PARTY_NOTICES.md" in names
