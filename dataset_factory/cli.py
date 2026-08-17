from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from .models import DatasetSpec, ResearchEvidence
from .runner import PipelineRunner, submit_sft_candidates
from .store import RunStore, default_home
from .workflow import active_store, claim_next, create_brief, submit_agent_result


def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _print(value: Any) -> None:
    print(json.dumps(value, indent=2, sort_keys=True, default=str))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dataset-factory", description="Build auditable training datasets")
    parser.add_argument("--home", type=Path, default=None, help="run-store root (default: DATASET_FACTORY_HOME)")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="create a research run")
    create.add_argument("question")
    create.add_argument("--use", action="append", dest="uses")

    evidence = sub.add_parser("add-evidence", help="record an agent research evidence entry")
    evidence.add_argument("run")
    evidence.add_argument("evidence_json")

    propose = sub.add_parser("propose-spec", help="validate and propose a frozen specification")
    propose.add_argument("run")
    propose.add_argument("spec_json")

    validate = sub.add_parser("validate-spec", help="validate a specification without changing a run")
    validate.add_argument("spec_json")

    approve = sub.add_parser("approve", help="perform the one explicit human approval checkpoint")
    approve.add_argument("run")

    run = sub.add_parser("run", help="run or resume all deterministic stages")
    run.add_argument("run")

    status = sub.add_parser("status", help="show stage and agent-request progress")
    status.add_argument("run")

    requests = sub.add_parser("agent-requests", help="show pending or completed agent work")
    requests.add_argument("run")
    requests.add_argument("--status", choices=["pending", "complete"])

    submit = sub.add_parser("submit-sft", help="submit grounded SFT candidates from an agent")
    submit.add_argument("run")
    submit.add_argument("candidates_json")
    submit.add_argument("--request-id")
    submit.add_argument("--replace", action="store_true", help="replace all earlier candidates")

    listing = sub.add_parser("list", help="list local runs")
    listing.add_argument("--limit", type=int, default=50)

    workflow_start = sub.add_parser("workflow-start", help="start a run from a no-code brief")
    workflow_start.add_argument("brief", nargs="?")
    workflow_start.add_argument("--brief-file")
    workflow_start.add_argument("--use", action="append", dest="uses")

    workflow_next = sub.add_parser("workflow-next", help="claim the next task for this chat agent")
    workflow_next.add_argument("--owner", required=True)
    workflow_next.add_argument("--lease-seconds", type=int, default=900)

    workflow_submit = sub.add_parser("workflow-submit", help="submit a researched or synthesized agent result")
    workflow_submit.add_argument("run")
    workflow_submit.add_argument("request")
    workflow_submit.add_argument("result_json")

    workflow_status = sub.add_parser("workflow-status", help="show the active no-code workflow")
    workflow_status.add_argument("--run")

    records = sub.add_parser("eligible-records", help="page eligible records for grounded agent work")
    records.add_argument("run")
    records.add_argument("--offset", type=int, default=0)
    records.add_argument("--limit", type=int, default=25)
    records.add_argument("--max-content-chars", type=int, default=8000)

    control = sub.add_parser("control", help="pause, resume, or cancel a run")
    control.add_argument("run")
    control.add_argument("action", choices=["pause", "resume", "cancel"])
    control.add_argument("--reason")

    sub.add_parser("ui-url", help="print the authenticated local dashboard URL")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    home = args.home or default_home()
    try:
        if args.command == "create":
            store = RunStore.create(args.question, intended_uses=args.uses, home=home)
            _print(store.status())
        elif args.command == "validate-spec":
            spec = DatasetSpec.from_dict(_load_json(args.spec_json))
            _print({"valid": True, "name": spec.name, "sha256": spec.sha256})
        elif args.command == "list":
            root = home / "runs"
            runs = sorted((item for item in root.iterdir() if (item / "run.sqlite").is_file()), reverse=True) if root.is_dir() else []
            _print([RunStore(item).status() for item in runs[: args.limit]])
        elif args.command == "workflow-start":
            if args.brief_file:
                brief = Path(args.brief_file).read_text(encoding="utf-8")
            else:
                brief = args.brief or ""
            _print(create_brief(brief, intended_uses=args.uses, home=home).status())
        elif args.command == "workflow-next":
            task = claim_next(args.owner, home=home, lease_seconds=args.lease_seconds)
            _print(task or {"status": "idle", "message": "no agent task is waiting"})
        elif args.command == "workflow-submit":
            store = RunStore.open(args.run, home=home)
            _print(submit_agent_result(store, args.request, _load_json(args.result_json)))
        elif args.command == "workflow-status":
            store = RunStore.open(args.run, home=home) if args.run else active_store(home)
            _print(store.status() if store else {"status": "empty", "message": "no runs exist"})
        elif args.command == "eligible-records":
            if args.offset < 0 or not 1 <= args.limit <= 100:
                raise ValueError("offset must be nonnegative and limit must be 1..100")
            store = RunStore.open(args.run, home=home)
            path = store.run_dir / "artifacts" / "audit" / "records.parquet"
            if not path.is_file():
                raise FileNotFoundError("audit artifact is not complete")
            rows = [row for row in pq.read_table(path).to_pylist() if row["status"] == "eligible"]
            page = []
            for row in rows[args.offset : args.offset + args.limit]:
                page.append({
                    "record_id": row["record_id"],
                    "payload_type": row["payload_type"],
                    "source_uri": row["source_uri"],
                    "path": row["path"],
                    "split": row["split"],
                    "content": (row["content"] or "")[: args.max_content_chars],
                    "payload_json": (row["payload_json"] or "")[: args.max_content_chars],
                    "untrusted_instruction_flags": row["untrusted_instruction_flags"],
                })
            _print({"offset": args.offset, "limit": args.limit, "total": len(rows), "records": page})
        elif args.command == "control":
            store = RunStore.open(args.run, home=home)
            store.request_control(args.action, args.reason)
            _print(store.status())
        elif args.command == "ui-url":
            token_path = home / "ui-token"
            if not token_path.is_file():
                raise FileNotFoundError("dashboard has not started yet")
            host = os.environ.get("DATASET_FACTORY_BROWSER_HOST", "127.0.0.1")
            port = os.environ.get("DATASET_FACTORY_BROWSER_PORT", "8765")
            print(f"http://{host}:{port}/session/{token_path.read_text(encoding='utf-8').strip()}")
        else:
            store = RunStore.open(args.run, home=home)
            if args.command == "add-evidence":
                evidence = ResearchEvidence.from_dict(_load_json(args.evidence_json))
                _print({"evidence_id": store.add_evidence(evidence)})
            elif args.command == "propose-spec":
                spec = store.propose_spec(_load_json(args.spec_json))
                _print({"name": spec.name, "sha256": spec.sha256, "status": "awaiting_human"})
            elif args.command == "approve":
                spec = store.approve()
                _print({"name": spec.name, "sha256": spec.sha256, "status": "approved"})
            elif args.command == "run":
                _print(PipelineRunner(store).run())
            elif args.command == "status":
                _print(store.status())
            elif args.command == "agent-requests":
                _print(store.agent_requests(status=args.status))
            elif args.command == "submit-sft":
                values = _load_json(args.candidates_json)
                if isinstance(values, dict):
                    values = [values]
                if not isinstance(values, list):
                    raise ValueError("candidates JSON must be an object or list")
                count = submit_sft_candidates(store, values, args.request_id, replace=args.replace)
                _print({"submitted": count})
        return 0
    except Exception as error:
        print(json.dumps({"error": f"{type(error).__name__}: {error}"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
