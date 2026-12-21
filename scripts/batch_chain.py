#!/usr/bin/env python3
"""Generic batch chain: launch batch N+1 when batch N's stage completes.

Driven entirely by a JSON config (see batch_chain.example.json). State
lives in a JSON file:
  {"current_index": 2, "current_run_id": "...", "next_index": 3}

Invoked on a schedule (e.g. every 15 minutes by an automation). Idempotent:
if the current batch is still running its advance-on stage, or the next
batch is already launched, it does nothing.

Usage:
  batch_chain.py <config.json>
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def cli(*args: str) -> dict:
    result = subprocess.run(
        [sys.executable, "-m", "dataset_factory.cli", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode != 0:
        raise RuntimeError(f"CLI {' '.join(args)} failed: {result.stderr.strip()[:300]}")
    return json.loads(result.stdout)


def render(template: str, values: dict) -> str:
    for key, value in values.items():
        template = template.replace("{" + key + "}", str(value))
    return template


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: batch_chain.py <config.json>")
    config = json.loads(Path(sys.argv[1]).read_text())
    state_path = Path(config.get("state_path", "data/dataset_factory/batch-chain-state.json"))
    if not state_path.is_absolute():
        state_path = REPO_ROOT / state_path
    state = json.loads(state_path.read_text()) if state_path.is_file() else {}
    current_id = state.get("current_run_id")
    next_index = int(state.get("next_index", 1))
    advance_on = config.get("advance_on", "acquire")

    if current_id:
        status = cli("status", current_id)
        stage = next(s for s in status["stages"] if s["stage"] == advance_on)
        if stage["status"] != "complete":
            print(f"batch {state.get('current_index')} still {advance_on}-ing ({stage['status']}); waiting")
            return 0
        print(f"batch {state.get('current_index')} {advance_on} complete; advancing")

    if next_index > int(config["max_index"]):
        print("all batches launched")
        return 0

    values = {
        "index": next_index,
        "batch_size": config.get("batch_size", ""),
        "source_run": config.get("source_run", ""),
        "spec_path": render(config["spec_path_template"], {"index": next_index}),
    }
    spec_path = Path(values["spec_path"])
    if not spec_path.is_absolute():
        spec_path = REPO_ROOT / spec_path
    generator = [render(part, values) for part in config["spec_generator"]]
    generator = [sys.executable if part == "{python}" else part for part in generator]
    subprocess.run(
        generator,
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    run = cli("create", render(config["brief_template"], {"index": next_index}))
    run_id = run["run_id"]
    cli("propose-spec", run_id, str(spec_path))
    cli("approve", run_id)
    log_path = REPO_ROOT / "data" / "dataset_factory" / "runs" / run_id / "launch.log"
    with log_path.open("w") as log:
        subprocess.Popen(
            [sys.executable, "-m", "dataset_factory.cli", "run", run_id],
            cwd=REPO_ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {"current_index": next_index, "current_run_id": run_id, "next_index": next_index + 1},
            indent=2,
        )
        + "\n"
    )
    print(f"launched batch {next_index}: {run_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
