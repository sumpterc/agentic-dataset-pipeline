from __future__ import annotations

from pathlib import Path
from typing import Any

from .models import ResearchEvidence
from .runner import submit_sft_candidates
from .store import RunStore, default_home


ACTIONABLE_STATES = {
    "research",
    "awaiting_agent",
    "awaiting_human",
    "queued",
    "running",
    "paused",
    "failed",
}


def stores(home: Path | None = None) -> list[RunStore]:
    root = (home or default_home()) / "runs"
    if not root.is_dir():
        return []
    return [
        RunStore(path)
        for path in sorted(root.iterdir(), reverse=True)
        if (path / "run.sqlite").is_file()
    ]


def active_store(home: Path | None = None) -> RunStore | None:
    candidates = stores(home)
    for store in candidates:
        if store.get_meta("run_state", "research") in ACTIONABLE_STATES:
            return store
    return candidates[0] if candidates else None


def create_brief(
    brief: str,
    *,
    intended_uses: list[str] | None = None,
    home: Path | None = None,
) -> RunStore:
    value = brief.strip()
    if not value:
        raise ValueError("dataset brief cannot be empty")
    store = RunStore.create(value, intended_uses=intended_uses, home=home)
    request_id = store.request_agent(
        "research_spec",
        {
            "brief": value,
            "intended_uses": store.get_meta("intended_uses"),
            "instruction": (
                "Use the create-dataset skill to investigate the subject, desired training behavior, source "
                "types, bulk acquisition options, coverage, and rights. Return evidence and a Dataset Factory "
                "spec_version 2 proposal with metadata.dataset_design. Never approve it."
            ),
        },
    )
    store.set_stage("research", "awaiting_agent", {"request_id": request_id})
    store.set_meta("run_state", "awaiting_agent")
    return store


def claim_next(
    owner: str, *, home: Path | None = None, lease_seconds: int = 900
) -> dict[str, Any] | None:
    if not owner.strip():
        raise ValueError("agent owner cannot be empty")
    for store in stores(home):
        current = store.current_agent_request(owner)
        if current:
            return {"run_id": store.get_meta("run_id"), **current}
    for store in stores(home):
        task = store.claim_agent_request(owner, lease_seconds=lease_seconds)
        if task:
            return {"run_id": store.get_meta("run_id"), **task}
    return None


def submit_agent_result(
    store: RunStore,
    request_id: str,
    response: dict[str, Any],
) -> dict[str, Any]:
    requests = {
        item["request_id"]: item for item in store.agent_requests()
    }
    if request_id not in requests:
        raise ValueError(f"unknown agent request: {request_id}")
    request = requests[request_id]
    if request["request_type"] == "research_spec":
        evidence = response.get("evidence") or []
        specification = response.get("specification")
        if not isinstance(evidence, list) or not isinstance(specification, dict):
            raise ValueError("research result requires evidence[] and specification")
        evidence_ids = [
            store.add_evidence(ResearchEvidence.from_dict(item)) for item in evidence
        ]
        spec = store.propose_spec(specification)
        store.complete_agent_request(
            request_id,
            {"evidence_ids": evidence_ids, "spec_sha256": spec.sha256},
        )
        return {
            "status": "awaiting_human",
            "evidence_ids": evidence_ids,
            "spec_sha256": spec.sha256,
        }
    if request["request_type"] == "grounded_sft":
        candidates = response.get("candidates") or []
        if not isinstance(candidates, list):
            raise ValueError("grounded SFT result requires candidates[]")
        count = submit_sft_candidates(
            store, candidates, request_id=request_id, replace=True
        )
        return {"status": "queued", "submitted": count}
    store.complete_agent_request(request_id, response)
    return {"status": "complete"}
